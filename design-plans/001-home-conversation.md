# Keep conversations on Home

Written against fb222dd and the local companion changes.

The Android build embeds gig/hud.html and requests /?companion. The current
Home form and the companion Ask GIG destination route to the same assistant.
The user selected Home as the sole conversation destination and asked for
a clean Home after reload.

Keep the Dusk Ask field, Voice session, and camera on Home. Move the same
response and voice details into a disclosure on Home. Start the visible
conversation at the first workspace sync after the page loads. New Telegram
and app turns appear in that session. The persistent backend history is shared
and remains available for recall.

Verify keyboard navigation, a fresh reload, an app turn and an inbound
Telegram turn. Check that the camera and voice controls stay reachable.
The Mac HUD retains its technical navigation.
