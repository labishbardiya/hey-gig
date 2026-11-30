package org.heygig.companion;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.media.AudioAttributes;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Vibrator;
import android.provider.Settings;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

public final class ReminderAlarm extends BroadcastReceiver {
    private static final String PREFS = "reminder_alerts";
    private static final String CHANNEL = "reminders";
    private static final long RECENT = 5 * 60 * 1000;

    private static PendingIntent operation(Context context, String id, long due) {
        Intent intent = new Intent(context, ReminderAlarm.class)
            .setData(Uri.parse("heygig://reminder/" + id + "/" + due))
            .putExtra("id", id).putExtra("due", due);
        return PendingIntent.getBroadcast(context, 0, intent,
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    static boolean exactAllowed(Context context) {
        AlarmManager alarms = context.getSystemService(AlarmManager.class);
        return Build.VERSION.SDK_INT < 31 || alarms.canScheduleExactAlarms();
    }

    private static JSONObject read(SharedPreferences preferences) throws JSONException {
        return new JSONObject(preferences.getString("items", "{}"));
    }

    static synchronized void sync(Context context, String backend, String encoded) {
        if (encoded == null || encoded.length() > 70_000) return;
        SharedPreferences preferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        AlarmManager alarms = context.getSystemService(AlarmManager.class);
        NotificationManager notifications = context.getSystemService(NotificationManager.class);
        boolean exact = exactAllowed(context);
        boolean newBackend = !backend.equals(preferences.getString("backend", ""));
        int boot = Settings.Global.getInt(context.getContentResolver(), Settings.Global.BOOT_COUNT, -1);
        boolean newBoot = boot != preferences.getInt("boot", -1);
        long now = System.currentTimeMillis();
        try {
            JSONObject previous = read(preferences);
            JSONObject next = new JSONObject();
            JSONArray items = new JSONArray(encoded);
            if (items.length() > 100) return;
            for (int i = 0; i < items.length(); i++) {
                JSONObject entry = items.getJSONObject(i);
                String id = entry.getString("id");
                String title = entry.getString("title").trim();
                long due = entry.getLong("due");
                if (!id.matches("[1-9][0-9]{0,18}") || title.isEmpty() || title.length() > 200 ||
                        due < now - RECENT) continue;
                JSONObject before = newBackend ? null : previous.optJSONObject(id);
                boolean sameTime = before != null && before.optLong("due") == due;
                boolean fired = sameTime && before.optBoolean("fired");
                next.put(id, new JSONObject().put("title", title).put("due", due).put("fired", fired));
                if (!fired && (!sameTime || newBoot || exact != preferences.getBoolean("exact", false))) {
                    long time = Math.max(now, due);
                    PendingIntent pending = operation(context, id, due);
                    try {
                        if (exact) alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, time, pending);
                        else alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, time, pending);
                    } catch (SecurityException denied) {
                        alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, time, pending);
                        exact = false;
                    }
                }
            }
            for (java.util.Iterator<String> keys = previous.keys(); keys.hasNext();) {
                String id = keys.next();
                long oldDue = previous.getJSONObject(id).getLong("due");
                if (newBackend || !next.has(id) || next.getJSONObject(id).getLong("due") != oldDue) {
                    // The same ID and due can occur on two backends. Keep the newly scheduled alarm in that case.
                    if (!next.has(id) || next.getJSONObject(id).getLong("due") != oldDue) {
                        alarms.cancel(operation(context, id, oldDue));
                    }
                    if (newBackend || oldDue > now) notifications.cancel(id, 1);
                }
            }
            String serialized = next.toString();
            if (newBackend || newBoot || exact != preferences.getBoolean("exact", false) ||
                    !serialized.equals(preferences.getString("items", "{}"))) {
                preferences.edit().putString("backend", backend).putString("items", serialized)
                    .putBoolean("exact", exact).putInt("boot", boot).apply();
            }
        } catch (JSONException ignored) {
            // Keep the last synced schedule if an invalid snapshot arrives.
        }
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        synchronized (ReminderAlarm.class) {
            SharedPreferences preferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            String id = intent.getStringExtra("id");
            long due = intent.getLongExtra("due", 0);
            try {
                JSONObject items = read(preferences);
                JSONObject item = id == null ? null : items.optJSONObject(id);
                if (item == null || item.optBoolean("fired") || item.getLong("due") != due) return;
                NotificationManager notifications = context.getSystemService(NotificationManager.class);
                Vibrator vibrator = context.getSystemService(Vibrator.class);
                boolean vibration = vibrator != null && vibrator.hasVibrator();
                NotificationChannel channel = new NotificationChannel(CHANNEL, "Due reminders",
                    NotificationManager.IMPORTANCE_HIGH);
                if (vibration) {
                    channel.enableVibration(true);
                    channel.setVibrationPattern(new long[]{0, 250, 150, 250});
                }
                channel.setSound(RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION),
                    new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_NOTIFICATION).build());
                notifications.createNotificationChannel(channel);
                Intent open = new Intent(context, MainActivity.class);
                PendingIntent content = PendingIntent.getActivity(context, 0, open, PendingIntent.FLAG_IMMUTABLE);
                notifications.notify(id, 1, new Notification.Builder(context, CHANNEL)
                    .setSmallIcon(android.R.drawable.ic_popup_reminder)
                    .setContentTitle("Hey GIG reminder").setContentText(item.getString("title"))
                    .setCategory(Notification.CATEGORY_REMINDER).setVisibility(Notification.VISIBILITY_PRIVATE)
                    .setContentIntent(content).setAutoCancel(true).build());
                item.put("fired", true);
                preferences.edit().putString("items", items.toString()).apply();
            } catch (JSONException ignored) {
                // The user can still see the due reminder in Hey GIG.
            }
        }
    }
}
