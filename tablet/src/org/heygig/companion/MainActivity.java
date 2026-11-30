package org.heygig.companion;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.NotificationManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.util.Base64;
import android.os.Bundle;
import android.os.Build;
import android.provider.Settings;
import android.webkit.GeolocationPermissions;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.Toast;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private static final String LOCAL = "http://127.0.0.1:18765";
    private static final int MICROPHONE_PERMISSION = 101;
    private static final int SAVE_FILE = 102;
    private static final int PICK_VIDEO = 103;
    private static final int LOCATION_PERMISSION = 104;
    private static final int MAX_EXPORT_BYTES = 24 * 1024 * 1024;
    private PermissionRequest microphoneRequest;
    private GeolocationPermissions.Callback locationCallback;
    private String locationOrigin;
    private ValueCallback<Uri[]> pendingVideo;
    private byte[] pendingExport;
    private WebView view;
    private volatile String backend;
    private String defaultBackend;

    private static String backendOrigin(String address) {
        Uri uri = Uri.parse(address.trim());
        String host = uri.getHost();
        int port = uri.getPort();
        if (host == null || !host.matches("[A-Za-z0-9][A-Za-z0-9.-]*")
                || uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null
                || (uri.getPath() != null && !uri.getPath().isEmpty() && !"/".equals(uri.getPath()))
                || port == 0 || port > 65535) return null;
        if (LOCAL.equals(address.trim().replaceFirst("/$", ""))) return LOCAL;
        if (!"https".equals(uri.getScheme())) return null;
        String origin = "https://" + host + (port < 0 ? "" : ":" + port);
        return origin.equals(address.trim().replaceFirst("/$", "")) ? origin : null;
    }

    private boolean isCompanionOrigin(Uri uri) {
        Uri origin = Uri.parse(backend);
        return origin.getScheme().equals(uri.getScheme()) && origin.getHost().equals(uri.getHost())
            && origin.getPort() == uri.getPort() && uri.getUserInfo() == null;
    }

    private void showSettings() {
        EditText address = new EditText(this);
        address.setSingleLine();
        address.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        address.setText(backend);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Hey GIG backend")
            .setMessage("Enter the HTTPS address of your Mac or RTX PC.")
            .setView(address).setNegativeButton("Cancel", null)
            .setNeutralButton("Use default", null).setPositiveButton("Save", null).create();
        dialog.setOnShowListener(unused -> {
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(button -> address.setText(defaultBackend));
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
                String next = backendOrigin(address.getText().toString());
                if (next == null) {
                    address.setError("Use an HTTPS origin with an optional port.");
                    return;
                }
                if (!next.equals(backend)) {
                    backend = next;
                    getPreferences(MODE_PRIVATE).edit().putString("backend", backend).remove("token").apply();
                    view.loadUrl(backend + "/?companion");
                }
                dialog.dismiss();
            });
        });
        dialog.show();
    }

    private class CompanionBridge {
        @JavascriptInterface public void openPublicLink(String address) {
            if (address == null || address.length() > 2048) return;
            runOnUiThread(() -> {
                if (!(backend + "/?companion").equals(view.getUrl())) return;
                Uri uri = Uri.parse(address);
                String scheme = uri.getScheme();
                if (!("https".equalsIgnoreCase(scheme) || "http".equalsIgnoreCase(scheme)) ||
                        uri.getHost() == null || uri.getUserInfo() != null) return;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE));
                } catch (ActivityNotFoundException ignored) {
                    Toast.makeText(MainActivity.this, "No browser can open this link.", Toast.LENGTH_SHORT).show();
                }
            });
        }

        @JavascriptInterface public void syncReminders(String address, String reminders) {
            runOnUiThread(() -> {
                if (backend.equals(address) && (backend + "/?companion").equals(view.getUrl())) {
                    ReminderAlarm.sync(MainActivity.this, backend, reminders);
                }
            });
        }

        @JavascriptInterface public boolean canNotifyReminders() {
            return getSystemService(NotificationManager.class).areNotificationsEnabled();
        }

        @JavascriptInterface public boolean canScheduleExactReminders() {
            return ReminderAlarm.exactAllowed(MainActivity.this);
        }

        @JavascriptInterface public void enableReminderAlerts() {
            runOnUiThread(() -> {
                if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                        != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 901);
                } else {
                    startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                        .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()));
                }
            });
        }

        @JavascriptInterface public void enableExactReminders() {
            if (Build.VERSION.SDK_INT < 31) return;
            runOnUiThread(() -> {
                if (!ReminderAlarm.exactAllowed(MainActivity.this)) {
                    startActivity(new Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                        Uri.parse("package:" + getPackageName())));
                }
            });
        }

        @JavascriptInterface public void settings() {
            runOnUiThread(() -> showSettings());
        }

        @JavascriptInterface public boolean saveExport(String filename, String mime, String encoded) {
            if (!filename.matches("hey-gig[-a-zA-Z0-9.]{1,80}")
                    || !("application/pdf".equals(mime) || "application/json".equals(mime))
                    || encoded.length() > 4 * ((MAX_EXPORT_BYTES + 2) / 3)) return false;
            byte[] bytes;
            try {
                bytes = Base64.decode(encoded, Base64.DEFAULT);
            } catch (IllegalArgumentException exception) {
                return false;
            }
            if (bytes.length == 0 || bytes.length > MAX_EXPORT_BYTES) return false;
            runOnUiThread(() -> {
                if (pendingExport != null) {
                    Toast.makeText(MainActivity.this, "Finish saving the previous file first.", Toast.LENGTH_SHORT).show();
                    return;
                }
                pendingExport = bytes;
                Intent save = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType(mime).putExtra(Intent.EXTRA_TITLE, filename);
                try {
                    startActivityForResult(save, SAVE_FILE);
                } catch (ActivityNotFoundException exception) {
                    pendingExport = null;
                    Toast.makeText(MainActivity.this, "File picker unavailable.", Toast.LENGTH_LONG).show();
                }
            });
            return true;
        }

        @JavascriptInterface public void saveToken(String address, String token) {
            runOnUiThread(() -> {
                if (backend.equals(address) && (backend + "/?companion").equals(view.getUrl())
                        && token != null && token.length() >= 24 && token.length() <= 4096
                        && !token.equals(getPreferences(MODE_PRIVATE).getString("token", ""))) {
                    getPreferences(MODE_PRIVATE).edit().putString("token", token).apply();
                }
            });
        }
    }

    private static boolean isExternalHandoff(Uri uri) {
        if (!"https".equals(uri.getScheme()) || uri.getPort() != -1 || uri.getUserInfo() != null) return false;
        String host = uri.getHost();
        String path = uri.getPath();
        if (path == null) return false;
        return ("wa.me".equals(host) && path.matches("/[1-9][0-9]{7,14}"))
            || ("www.google.com".equals(host) && "/maps/dir/".equals(path))
            || ("drive.google.com".equals(host) && path.startsWith("/file/d/"));
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == PICK_VIDEO) {
            ValueCallback<Uri[]> callback = pendingVideo;
            pendingVideo = null;
            if (callback != null) callback.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode, data));
            return;
        }
        if (requestCode != SAVE_FILE) return;
        byte[] bytes = pendingExport;
        pendingExport = null;
        Uri destination = data == null ? null : data.getData();
        if (resultCode != RESULT_OK || destination == null || bytes == null) return;
        new Thread(() -> {
            String message;
            try (OutputStream output = getContentResolver().openOutputStream(destination, "wt")) {
                if (output == null) throw new IOException("No file stream");
                output.write(bytes);
                message = "Hey GIG file saved.";
            } catch (IOException | SecurityException exception) {
                message = "Could not save the Hey GIG file.";
            }
            final String notice = message;
            runOnUiThread(() -> Toast.makeText(MainActivity.this, notice, Toast.LENGTH_LONG).show());
        }).start();
    }

    private void handleMicrophoneRequest(PermissionRequest request) {
        String[] resources = request.getResources();
        if (!isCompanionOrigin(request.getOrigin()) || resources.length != 1
                || !PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resources[0])
                || microphoneRequest != null) {
            request.deny();
            return;
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            return;
        }
        microphoneRequest = request;
        requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, MICROPHONE_PERMISSION);
    }

    private boolean isLocationOriginAllowed(String origin) {
        return isCompanionOrigin(Uri.parse(origin)) && (backend + "/?companion").equals(view.getUrl());
    }

    private boolean hasPreciseLocation() {
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    private void handleLocationRequest(String origin, GeolocationPermissions.Callback callback) {
        if (!isLocationOriginAllowed(origin) || locationCallback != null) {
            callback.invoke(origin, false, false);
            return;
        }
        if (hasPreciseLocation()) {
            callback.invoke(origin, true, false);
            return;
        }
        locationCallback = callback;
        locationOrigin = origin;
        requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
            Manifest.permission.ACCESS_COARSE_LOCATION}, LOCATION_PERMISSION);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == LOCATION_PERMISSION) {
            GeolocationPermissions.Callback callback = locationCallback;
            String origin = locationOrigin;
            locationCallback = null;
            locationOrigin = null;
            if (callback != null) callback.invoke(origin, hasPreciseLocation() && isLocationOriginAllowed(origin), false);
            return;
        }
        if (requestCode != MICROPHONE_PERMISSION || microphoneRequest == null) return;

        PermissionRequest request = microphoneRequest;
        microphoneRequest = null;
        if (grantResults.length == 1 && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
            request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        } else {
            request.deny();
        }
    }

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        defaultBackend = LOCAL;
        try (InputStream file = getAssets().open("backend.txt")) {
            byte[] bytes = new byte[1024];
            int count = file.read(bytes);
            String candidate = count > 0 ? backendOrigin(new String(bytes, 0, count, java.nio.charset.StandardCharsets.UTF_8)) : null;
            if (candidate != null) defaultBackend = candidate;
        } catch (IOException ignored) {
            // Builds without an embedded endpoint can use USB or configure HTTPS.
        }
        backend = getPreferences(MODE_PRIVATE).getString("backend", defaultBackend);
        view = new WebView(this);
        view.addJavascriptInterface(new CompanionBridge(), "HeyGigDevice");
        view.getSettings().setJavaScriptEnabled(true);
        view.getSettings().setDomStorageEnabled(true);
        view.getSettings().setGeolocationEnabled(true);
        view.getSettings().setAllowFileAccess(false);
        view.getSettings().setAllowContentAccess(false);
        view.getSettings().setMediaPlaybackRequiresUserGesture(false);
        view.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onGeolocationPermissionsShowPrompt(String origin, GeolocationPermissions.Callback callback) {
                handleLocationRequest(origin, callback);
            }

            @Override
            public void onGeolocationPermissionsHidePrompt() {
                locationCallback = null;
                locationOrigin = null;
            }

            @Override
            public boolean onShowFileChooser(WebView web, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (!(backend + "/?companion").equals(web.getUrl())) {
                    callback.onReceiveValue(null);
                    return true;
                }
                if (pendingVideo != null) pendingVideo.onReceiveValue(null);
                pendingVideo = callback;
                Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("video/*");
                try {
                    startActivityForResult(pick, PICK_VIDEO);
                } catch (ActivityNotFoundException exception) {
                    pendingVideo = null;
                    callback.onReceiveValue(null);
                    Toast.makeText(MainActivity.this, "Video picker unavailable.", Toast.LENGTH_LONG).show();
                }
                return true;
            }

            @Override
            public void onPermissionRequest(PermissionRequest request) {
                handleMicrophoneRequest(request);
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest request) {
                if (request == microphoneRequest) microphoneRequest = null;
            }
        });
        view.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView web, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (isCompanionOrigin(uri)) return request.isForMainFrame() && !(backend + "/?companion").equals(uri.toString());
                if (request.isForMainFrame() && request.hasGesture() && isExternalHandoff(uri)) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE));
                    } catch (ActivityNotFoundException exception) {
                        Toast.makeText(MainActivity.this, "No app can open this link.", Toast.LENGTH_LONG).show();
                    }
                }
                return true;
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView web, WebResourceRequest request) {
                Uri url = request.getUrl();
                if (isCompanionOrigin(url)) {
                    if (request.isForMainFrame() && (backend + "/?companion").equals(url.toString())) {
                        try {
                            return new WebResourceResponse("text/html", "UTF-8", getAssets().open("companion.html"));
                        } catch (IOException ignored) {
                            // Fall back to the server's copy.
                        }
                    }
                    String script = bundledScript(url.getPath());
                    if (!request.isForMainFrame() && script != null) {
                        try {
                            return new WebResourceResponse("text/javascript", "UTF-8",
                                getAssets().open(script));
                        } catch (IOException ignored) {
                            // Fall back to the server's copy.
                        }
                    }
                    if (!request.isForMainFrame()) return null;
                }
                return new WebResourceResponse("text/plain", "UTF-8", new ByteArrayInputStream(new byte[0]));
            }

            private String bundledScript(String path) {
                if (path == null) return null;
                switch (path) {
                    case "/assets/markdown-it.js": return "markdown-it.min.js";
                    case "/assets/katex.js": return "katex.min.js";
                    case "/assets/mhchem.js": return "mhchem.min.js";
                    case "/assets/math-markdown.js": return "math_markdown.js";
                    default: return null;
                }
            }

            @Override
            public void onPageFinished(WebView web, String url) {
                String token = getPreferences(MODE_PRIVATE).getString("token", null);
                if (token == null) token = getIntent().getStringExtra("session_token");
                getIntent().removeExtra("session_token");
                if ((backend + "/?companion").equals(url) && token != null) {
                    web.evaluateJavascript("document.getElementById('token').value=" +
                        JSONObject.quote(token) + ";document.getElementById('connect').click()", null);
                }
            }
        });
        setContentView(view);
        view.loadUrl(backend + "/?companion");
    }
}
