# Hey GIG

Hey GIG is a university glasses prototype with a Raspberry Pi capture unit, a Mac glasses display, a Samsung tablet companion, and a backend that will move from the Mac to the lab RTX PC.

| Milestone | Demonstration |
| --- | --- |
| 1. Hardware and live feeds | See both physical cameras on the Mac, hear a test phrase through the Pi-paired earbuds, verify microphone input, and complete a 20-minute bench run. |
| 2. Conversational assistant | Speak a question, interrupt the answer, scan several pages into a searchable PDF, review it on the tablet, and approve an external action. Add two-way English/Hindi translation and test the privacy switch across capture devices. |
| 3. Integrations and lab deployment | Move inference to the RTX PC, add public research with god-scrape, Google services, messaging, CALL-E, routines, and the remaining selected features. Demonstrate recovery when the network or a provider fails. |

## Part one

### 1. Identify the board and both cameras

In a terminal on the Pi, or in its SSH session, run:

```sh
hostname
vcgencmd measure_temp
rpicam-hello --list-cameras
v4l2-ctl --list-devices
```

Look for a USB camera with a capture node (the tested setup used /dev/video0) and a CSI sensor such as imx219. Device numbers may change on reboot. Codec and ISP devices are internal components. For a missing USB camera, plug it directly into the Pi and repeat the device listing.

### 2. Check the USB camera independently

On the Pi, close any other camera viewer and run:

```sh
timeout 15s ffmpeg -hide_banner -nostdin -f v4l2 -framerate 15 -video_size 640x480 -i /dev/video0 -frames:v 30 -f null -
```

Look for a final frame count of 30. This test discards the frames.

### 3. Open the USB feed on the Mac

The USB sender uses the FFmpeg capture mode from step 2. In a fresh **Mac Terminal** window, change into this repository and run the following, substituting your current Pi SSH login:

```sh
python3 -m gig.preview gig@PI_ADDRESS --camera usb
```

Enter the Pi password in that terminal when SSH asks. Open the local URL printed by the launcher, paste the session token into the viewer, and choose **Connect**. Move a sheet of paper in front of the USB camera. The **reading** image should move. Press Ctrl+C in the launcher terminal when finished.

The launcher needs Python 3.10+ and OpenSSH on the Mac. It sends the camera code over one SSH session and forwards the Pi's loopback port to the local viewer. Frames stay in memory and expire after five seconds. **Stop preview** hides the browser image. **Ctrl+C in the launcher** ends capture. A lost SSH session stops the senders once the Pi detects closure. If the remote port is already used, choose a different one with `--remote-port 18881`.

### 4. Test the ribbon camera by itself

If the sensor is missing, shut down the Pi, wait for shutdown to finish, and disconnect power before touching the ribbon. Connect the camera directly to its CSI camera port with a short known-good ribbon, fully insert both ends, latch them, then restore power. Reconnect over SSH and repeat `rpicam-hello --list-cameras`. Once the sensor appears, run:

```sh
timeout -k 2s 12s rpicam-still --nopreview -t 1500 -o /tmp/gig-scene-check-$$.jpg && file /tmp/gig-scene-check-$$.jpg
```

Expect a new JPEG with image dimensions. This step saves a test photo under /tmp on the Pi. A timeout or missing sensor means the CSI path still needs diagnosis. Check the exact board, connector and ribbon before changing boot settings. Test one hardware change at a time.

### 5. See both cameras together

The CSI sender uses `rpicam-vid` and FFmpeg. Stop any previous preview, then run the Mac launcher with `--camera both`. Cover one lens at a time. Confirm that the USB camera changes **reading**, and the ribbon camera changes **scene**. Compare the reading image with the printed page at your intended working distance.

### 6. Test the wearer’s earbuds

Pair the earbuds through the Pi's desktop Bluetooth menu. In its Sound settings select the headset profile supporting input and output. Use `wpctl status` as the logged-in desktop user to verify the active input and output are the Bluetooth headset. With the volume low, play a short sound on the Pi. Record and replay a short spoken phrase with the desktop recorder or PipeWire commands:

```sh
pw-record /tmp/gig-earbud-check.wav
# Speak, press Ctrl+C, then run the next command.
pw-play /tmp/gig-earbud-check.wav
```

Confirm the wearer hears the phrase and that the selected input is the earbud microphone. This is a deliberate short test recording.

### 7. Run the bench test

Run both previews for 20 minutes. Keep a second Pi terminal open and use `watch -n 5 'vcgencmd measure_temp && vcgencmd get_throttled'`. Record the initial and final temperature, highest observed temperature, initial/final throttling flags, feed interruptions, and audio dropouts. Check the microphone and playback while both feeds run. Stop the launcher and confirm the camera devices can be opened again. Stop early if sustained heat or current throttling returns. Full electrical privacy-switch verification belongs to milestone two.

## Searchable PDF export

Start the Mac preview and connect to the reading camera. Hold each page steady in
view and tap **+**. Review the thumbnails and exclude any
unwanted captures. Choose **Save searchable PDF** to download one PDF with up to
20 pages in capture order. The browser saves it using its download settings.

The backend uses OCRia-nano-1 through LiteParse for English pages. Set
`GIG_OCRIA_LIT` to the installed `lit` binary if it is outside
`~/.local/share/hey-gig/ocria/bin/lit`, then run `lit models pull ocria-nano`
with that installation. ReportLab embeds the recognized text over the camera
image and qpdf joins the pages. Keep Tesseract available for Hindi and for
pages that need fallback. OCR uses local temporary files during export.
The capture queue lasts for the lifetime of the browser tab.

Use a sharp, well-lit, upright image of printed text. The current mode expects a
block of English text. Searchability and recognition accuracy depend on the scan.

## Local verification

```sh
python3 -m unittest discover -s tests -v
```

## Local library and share approvals

PDF exports also enter the Library. Download a copy there or select **Draft
share**, enter the intended recipient, then select **Approve** or **Deny** in
Approvals. Activity records the export and each decision. Approved drafts are
shown as delivery pending. Delivery requires a separately configured provider.

The Mac stores PDFs, recipients, and activity in
`~/.local/share/hey-gig/library.sqlite3`. Set `GIG_LIBRARY` to a different
SQLite file to keep demo data separate. Use a dedicated file for scans you want
to keep separate from your regular library.

## Automatic capture and structured text

On the Mac, create a scan environment with Python 3.12:

```sh
uv venv --python 3.12 .venv-scan
uv pip install --python .venv-scan/bin/python -r requirements-scan.txt
.venv-scan/bin/python -m gig.preview gig@172.16.54.205 --camera usb --device /dev/video0
```

Enable **Auto-capture**, frame all four corners of a printed sheet against a
contrasting background, and hold it steady. The HUD checks sharpness and
corner movement, straightens the page, and suppresses visually similar
captures. If two pages look alike or the corners are difficult to detect,
use **Add page**. Remove a captured page to allow it to be captured again.

**Extract text** displays recognized English lines in page order. **Save
extraction JSON** downloads the lines and words, each word's confidence and
bounding box in processed OCR image pixels. Text extraction straightens and enhances manual and automatic captures. **Save searchable PDF** still exports the
reviewed page order. See [extraction trade-offs and Mac results](ARCHITECTURE.md)
for the comparison with PaddleOCR.

## Android companion release

Download the APK from [GitHub Releases](https://github.com/labishbardiya/hey-gig/releases).
The portable build ships without a private backend address, certificates, or
credentials. See [Android setup](tablet/README.md) for the backend and tablet
connection options.

The tablet Home view starts with a clean session transcript on reload.
App and Telegram share saved workspace history. A paired private Telegram bot
mirrors new app turns as text. Set `GIG_TELEGRAM_MIRROR_APP=0` on the backend
to keep app turns out of Telegram messages while retaining shared recall.

Use the Home camera menu to capture a photo manually. QR results on Home are
read from the live view and displayed as text. Each saved photo is analyzed
locally for text, paper boundaries and visual context. In Library, select
photos in page order and choose whether to extract the paper or keep each
entire photo. Saved photo evidence and PDF pages are linked in SQLite and
indexed for retrieval. Photos are processed by the configured local visual
model. No NVIDIA endpoint is required for this configuration.

## USB tablet companion

Build with Android SDK Platform 34, Build Tools 34.0.0 and JDK 17:

```sh
./tablet/build.sh
adb install -r tablet/build/hey-gig.apk
adb reverse tcp:18765 tcp:18765
```

Use `--port 18765` when starting `gig.preview` on the Mac, then enter that
session's token in the tablet app. Both screens then use the same receiver
and library. For library-only use, start `gig.server --port 18765` with
`GIG_TOKEN` set. The app uses USB loopback and requires the Mac server.
With `--identity-file`, the preview keeps the companion available and retries
the Pi connection after a disconnect. The camera returns when SSH and the
camera are available again.

The companion shows saved documents, share approvals, activity, reminders and
routines. Reminders become due in the running backend and appear in Activity.
The privacy switch clears the Mac receiver frame cache and releases the Pi camera when using the SSH preview launcher. The software control does not mute unrelated Pi audio.

## Local assistant

Start the Pi preview with `--identity-file` so the Mac can open an SSH
audio session. On the Mac install `whisper-cpp` and `poppler` with Homebrew.
Place the whisper.cpp English base model at
`~/.local/share/hey-gig/models/ggml-base.en.bin`, or set
`GIG_WHISPER_MODEL` to an alternate local model path. Speech replies use
macOS speech synthesis. Select a Galaxy Buds headset profile with both
input and output available in PipeWire on the Pi.

Open **Assistant** on the Mac or tablet. **Talk for 5 seconds** records
through the Pi buds, then transcribes and responds locally. The same
commands are available from the text field. Try these examples:

- Save a two-page scan with distinct terms, then ask
  “What does the scan say about lighthouse?” The assistant quotes a
  matching line from the most recent searchable PDF and names the page.
- Say “Remind me to charge the camera in 10 minutes.” Check Reminders
  for the saved entry. For a request without a supported interval, use
  **Choose reminder time** to complete the prefilled form.
- Save an **Open scanner** routine named “Scan desk.” Say “Run Scan desk”
  and check that Scanner opens and Activity logs the run.
- Pause camera capture. The Assistant disables Talk, the backend rejects
  new voice requests, and the Pi checks privacy during capture and playback.

This is an English push-to-talk prototype with keyword-based document
answers and a small set of local commands. Physical audio device
availability is checked on each request.

## CALL-E outbound calls

Open **Calls** on the Mac or tablet. Choose **Demo**, supply a recipient
label and a task, then select **Draft for approval**. Approve the demo in
Call history and watch it advance through accepted, in progress, and
completed. The final card includes a sample summary and transcript.
Denying a draft leaves it unsubmitted. Activity records status changes.

Live mode requires a key from the [CALL-E dashboard](https://dashboard.heycall-e.com/account/api-keys).
Set `CALLE_API_KEY` in the Mac launcher environment before starting
`gig.preview` or `gig.server`. Keep the key out of the tablet, chat, and Git.
Pick **Live CALL-E**, enter one authorized international number, review the
task and destination, and confirm **Approve and place call**. Calls V2 can
charge credits. Start with a consenting test recipient.

The Mac submits an immediate outbound call using the idempotency key
stored with its approved draft. If the initial request times out, the Mac
retries once using the same key and the same request body. It polls using the returned CALL-E resource
ID and resumes polling that ID after a restart. The separate billing ID
appears when CALL-E reports it. If submission is unconfirmed, check the
provider dashboard before creating another draft. Pre-dial cancellation is
best effort and does not hang up an active call. Call instructions, status,
and returned summaries and transcripts are kept in the existing local
SQLite library. The feature covers outbound Calls V2.

## Software privacy

**Pause camera and mic** stops the Pi camera and ends Hey GIG audio sessions
that overlap the pause. The receiver discards buffered frames and the HUD
clears its unsaved scan pages when it sees the privacy change. The paused
state persists across Mac backend restarts. Saved library documents and call
history remain available. Voice and camera resume after the user selects
**Resume camera and mic**. The control operates Hey GIG's capture processes.

To enable live CALL-E on the Mac without putting the key in the launch command,
save it in `~/.local/share/hey-gig/calle-api-key` with owner-only permissions
(`chmod 600`). The backend reads it at startup. An explicit environment key
takes precedence. After restart, the presence of **Live CALL-E** confirms that
the backend loaded a key. Provider authentication is confirmed separately.
A typed or spoken instruction such as “Draft a call to Campus Lab to ask
about opening hours” prefills the Calls form. Choose the call mode and review
the draft before the separate approval step.

To revise a scheduled reminder, choose **Edit** in Reminders, update the
text or due date, and select **Save changes**.

## Local translation and tools

**Translate** alternates five-second turns. On the USB-connected tablet,
**Speak English on Buds** captures the Pi headset and plays the Hindi reply
on the tablet. **Speak Hindi on tablet** captures the tablet mic and sends
the English reply to the Buds. Both transcripts appear on screen. The
Android companion requests microphone permission at first use. Capture
stops when the privacy switch changes or the backend becomes unreachable.

The Mac needs whisper.cpp, FFmpeg and macOS speech synthesis with **Lekha**
available. The Mac prefers the local Helsinki-NLP OPUS-MT models when
`~/.local/share/hey-gig/translation/venv/bin/python` contains CTranslate2 and
SentencePiece and the matching `en-hi-ct2` and `hi-en-ct2` directories contain
the converted models and their `source.spm` and `target.spm`. Hinglish keeps
common English terms used in the original sentence. Otherwise the translation
uses the local llama.cpp model below. The English ASR model is the existing `ggml-base.en.bin`.
Place `ggml-medium-q5_0.bin` in the same folder for Hindi transcription and
direct speech-to-English translation. The smaller `ggml-small-q5_1.bin` model
or a compatible `GIG_MULTILINGUAL_MODEL` override can also provide the
transcript for the local text translator. Start the
Qwen3 1.7B GGUF translation service on the Mac:

```sh
llama-server -m ~/.local/share/hey-gig/models/Qwen3-1.7B-Q8_0.gguf \
  --host 127.0.0.1 --port 18767 -c 2048 -ngl 99 --jinja --reasoning off \
  --cors-origins localhost --no-cors-credentials
```

**YouTube links** work in Ask GIG and the paired Telegram chat. Try
“Translate the directions in this Chinese video into English” with one
public HTTPS YouTube URL. Install `yt-dlp` on the inference host. Hey GIG
reads available captions and uses the local model to return a Markdown
guide with source timestamps. If captions are unavailable, paste an excerpt
after `Transcript:` in the same message (up to 4,000 characters including
the link and request). The guide can omit details, so check it against the
video before following it. The separate clip uploader accepts a short,
authorized Mandarin clip and produces English subtitles with local Whisper.

**Memory** in the Workspace sidebar shows recent captures, PDFs, delivery
records, and conversation references. Select a record to follow its saved
links. The assistant still uses SQLite and full-text search for retrieval.
The graph is a read-only view of recorded relationships and does not infer
new links between identities or topics.

**Tools** supports visual questions about one live USB frame when a local
vision-capable llama.cpp server listens at port 18768. The tested setup
uses SmolVLM2‑500M Q8 and its matching multimodal projector. **Read a public
source** uses the installed God Scrape runtime and returns matching
excerpts from the supplied public HTML URL, with the source attached.

## Drive, messaging, and Maps

In **Library → Upload or share a scan**, pick a saved scan and destination,
then review the destination under **Approvals**. Drive and Telegram submit
once after approval. An unconfirmed submission requires checking the provider
before creating another draft.

- **Google Drive** uses per-file OAuth access (`drive.file`). The Mac
  renews short-lived access tokens using a privately stored refresh token.
  A manual access token remains supported via `GIG_GOOGLE_DRIVE_TOKEN` or
  `python3 -m gig.provider_setup save drive` if no refresh credential is set.
- **Telegram** uses `GIG_TELEGRAM_BOT_TOKEN` or the owner-only
  `~/.local/share/hey-gig/telegram-bot-token` file. Use a chat ID for a chat
  that has started the bot or a channel where the bot can post. The PDF
  goes directly to that chat after approval.
- **WhatsApp** requires a successful Drive upload for the same scan. Review
  the international number and link under Approvals, then open WhatsApp
  and send from there. The recipient needs access to the Drive file.

**Maps** creates a Google Maps directions link from the two places and travel
mode you enter. Link creation needs no key. For optional in-app distance and
duration estimates, enable Google Routes and set `GIG_GOOGLE_MAPS_KEY` on the
Mac before launching the backend. Tablet companion v0.3 opens approved
WhatsApp and Drive links and user-selected Maps links in an external app.

### Set up live provider credentials

From the repository on the Mac, run the matching command below and paste the
value into its hidden Terminal prompt. Keep credentials out of chat and Git.

```sh
python3 -m gig.provider_setup save telegram
python3 -m gig.provider_setup save routes
```

**Drive.** Enable the Google Drive API and configure the OAuth app's Branding
and Audience. For an External app in Testing, add your account as a test user.
Create a **Desktop app** OAuth client and download its JSON. Move it to
`~/.local/share/hey-gig/google-drive-client.json`, set permissions to `600`, and
run `python3 -m gig.drive_authorize` from the repository on the Mac. Approve
limited Drive access in Safari. Run the same command again if Google revokes
the grant or its refresh token expires. Google expires these refresh tokens
after seven days while an External app is in Testing.

**Telegram.** Open [@BotFather](https://t.me/BotFather), send `/newbot`,
and save the resulting token. Open the new bot from the intended private test
account, tap **Start**, and send a short message. Run:

```sh
python3 -m gig.provider_setup telegram-chats
```

Use the numeric ID beside the private test chat. Prefer a dedicated test bot
with no webhook so the command can read its recent updates.

**Routes.** Enable Routes API in a Cloud project with billing enabled. Under
APIs & Services → Credentials, create an API key and choose **Restrict key →
Routes API**. If this Mac has a stable public egress IP, also apply that
server IP restriction. Save the key with the Routes command. In the app, use
**Maps → Request distance and time with Routes API** to request an estimate.

## Expanded local workflows

- The Assistant asks for one missing reminder or call detail at a time. For
  example, send “Remind me”, “Check the camera”, “Tomorrow”, then “5 PM”.
  Drafts expire after 30 minutes or when the Mac backend restarts. Calls
  still require review and approval in Calls.
- Say or type “Plan a project” in Assistant. It collects the idea, audience,
  first demo, and success criteria one at a time, then shows a Markdown brief
  you can review and copy.
- Local tutoring uses the llama.cpp chat model service. Start with
  “Explain” or “Solve”, then use “Follow up” in the same tab. Tutoring has
  no access to action tools.
- A routine can pause the camera and microphone before opening a selected
  screen. The existing single-action routines still work.
- OCR settings apply to extraction and the searchable PDF. Install
  `tesseract-lang` for Hindi and mixed-language pages.
- Translation supports a Hindi or Hinglish tablet reply and an early
  stop button while recording on the tablet.
- Tools reads or translates visible text and suggests a text-based image
  search using the local vision model. The search opens only on selection.
- Research accepts up to three public URLs and saves labeled excerpts in
  Activity for later search. Route steps, when available from Google Routes,
  can be reviewed one at a time in Maps.
## Rehearse the glasses demo

1. Open Assistant on the tablet, enable **Use live camera for questions**, and
   ask “What shape and color is the object?” If the camera view is blurred,
   the backend waits for a clearer frame. If the model needs more evidence,
   it retries once with up to three distinct frames. It asks for another
   angle when those frames are still insufficient.
2. On Home, frame all four paper corners against a contrasting surface and
   tap **Capture photo** once per page. In **Library → Create PDF**, select
   the photos in page order and choose **Extract the paper**. Choose **Keep
   the full photo** when you want the uncropped image. The saved PDF is
   searchable, and Ask GIG can look up its text and cite the page.
3. In Ask GIG, say “Upload PDF 3 to Drive,” using the number from Library.
   Approve the upload in **Approvals**. When the status shows delivery,
   ask “Get the Drive link for PDF 3.” Say “Send PDF 3 to me via Telegram”
   for your paired chat, or name an eligible numeric chat ID or public
   channel. Approve the Telegram attachment separately.
4. In Tools, compare a question across the SQLite FTS5 guide and the Python
   sqlite3 documentation. Expand **Source passages** to see what supports
   the answer. In Calls, draft a demo call and approve it. In Maps, enter an
   origin and destination and enable route estimates. Driving traffic can be
   selected when a Google Routes key is configured.
5. In Translate, use the tablet microphone for an English or Hindi turn.
   The camera view displays the translated caption after the turn. To show
   subtitles during playback, select a short MP4, MOV, or WebM clip with
   speech. This processes the first 30 seconds and accepts up to 16 MB.
6. Say “Remind me to prepare the demo on Friday at 5 pm,” or “Create a
   routine called Demo Prep to open the scanner.” Answer any follow-up,
   then open Automations to inspect or run the routine.

The vision service selects frames locally and keeps recent camera evidence
in memory. A voice question uses the frame window available when its recording
reaches the backend, before transcription. The privacy switch clears the
window and invalidates in-flight results. The tested local model is SmolVLM2.
Benchmark a quantized Qwen3.5-4B on the RTX PC before choosing it for the
presentation. Compare single-frame answers against adaptive capture on the
same questions, including blur, rapid movement, and missing evidence.
[ReQuest](https://arxiv.org/abs/2607.01737) · [StreamClarify](https://arxiv.org/abs/2611.01263) · [Qwen3.5-4B GGUF](https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF)

The scanner detects page contours, corrects the perspective, and normalizes
uneven lighting. OCRia-nano-1 powers structured English extraction and
searchable PDF export. Each English page uses the same recognized text in
the PDF layer and the memory index. Tesseract covers fallback pages and Hindi.
SQLite FTS5 indexes the page text and retrieves source passages without
calling a model or reopening the PDF. Existing searchable PDFs are indexed
from their text layers. Evaluate OCR and retrieval on actual demo printouts
before making accuracy or latency comparisons.
[OCRia model card](https://huggingface.co/llamaindex/OCRia-nano-1) · [SQLite FTS5](https://www.sqlite.org/fts5.html)

## Interruptible conversation

On the tablet, use **Home → Voice** beside Ask to start the local
conversation and **End voice** to close the microphone. The tablet microphone
captures speech and the tablet plays replies. Install a multilingual Whisper
model at the configured `GIG_WHISPER_CONVERSATION_MODEL` path for automatic
English and Hindi recognition. The backend uses the English model if the
multilingual model is absent. The Mac backend uses Tara for
English replies and Lekha for replies containing Devanagari. On macOS, set
`GIG_ASSISTANT_VOICE_EN` or `GIG_ASSISTANT_VOICE_HI` to another installed
voice if needed.

1. Open Assistant and tap **Local conversation**. Use a headset or the device's
   echo cancellation. **Talk for 5 seconds** is also available for a single turn.
2. With at least two saved scans, say “Upload this PDF to Drive.” Check the
   displayed scan order. While the assistant is speaking, say “Use the second
   scan.” The local microphone detector stops playback and sends the new turn
   to the configured Whisper model. Wait until the approval shows the new
   scan number, then tap **Approve and upload**.
3. Enable **Announce updates** during a conversation to hear confirmed Drive
   uploads or due reminders. Activity retains those events after the session.
   Ending the conversation, disconnecting, or pausing privacy stops the mic.
4. Edit language and style under **Saved preferences**. The supported cloud
   preference keys are `spoken_language` (`English`, `Hindi`, or `Hinglish`)
   and `reply_style` (`concise`, `warm`, or `detailed`).

Every approval specifies both a scan ID and the revision shown on screen.
Revising the request invalidates the prior revision. A cloud voice model can
propose or revise a draft. The authenticated UI records the user's approval.
The delivery worker publishes an announcement only after Drive returns success.

### Optional cloud duplex voice

On the backend host, install `requirements-livevoice.txt` into the backend
environment. Set `GIG_LIVE_ENABLED=1` and provide a key with GPT-Live access
using `python -m gig.provider_setup save openai` or `OPENAI_API_KEY` in the
service environment. The default model is
`gpt-live-1.1`, overridable with `GIG_LIVE_MODEL`. Restart the backend.
The **Cloud voice** button explicitly starts a session that sends microphone
audio to the provider. The Pi's camera feed and local tool execution stay on
the backend. Session audio storage is disabled in the API request. WebRTC media
uses same-LAN host candidates, so the tablet must reach the backend directly.
[Pipecat GPT-Live integration](https://docs.pipecat.ai/api-reference/server/services/s2s/openai-live)

On a Linux RTX host, install `ffmpeg`, `whisper-cli` and `espeak-ng` for
the local voice fallback. Use the Pi SSH destination and identity file with
`gig.preview` for camera ingest. Bind the tablet HTTPS listener to the RTX
PC's LAN address with a certificate the tablet trusts, and use that address
in the companion's connection settings.

The HUD shows reply and interruption timings. Local timings come from browser
playback and speech detection. Cloud timings come from server audio events.
For a ten-minute comparison, record English and Hinglish turns, interruptions,
wrong-scan attempts, and timing near the start and end. Use the same script
and audio setup for both engines.

### FastMCP and Letta

Install `requirements-agent-tools.txt` into a separate Python environment
and run `python -m gig.agent_tools` as a stdio server from the repository.
Set `GIG_LIBRARY` to the same SQLite file as the Hey GIG service if using
a custom path. The standalone tools read cited scans, reminders, and
explicit preferences. The `search_workspace` tool also retrieves shared
Telegram/tablet conversation context and recent task status. Approval
decisions stay inside Hey GIG.

For a local Letta deployment, install Letta Code and run the current App
Server on the backend host with `letta server --backend local --listen
ws://127.0.0.1:4500`. Create a dedicated local agent. Set `GIG_LETTA_URL`
to `ws://127.0.0.1:4500/ws` and `GIG_LETTA_AGENT_ID` to that agent's ID.
Set `GIG_LETTA_WS_TOKEN` if the App Server uses authentication. Hey GIG mirrors
explicit preferences into the agent's `hey-gig-preferences.md` memory
file. SQLite remains the authoritative store.
[Letta App Server](https://docs.letta.com/self-hosting/app-server)

### NVIDIA vision

Save the provider key on the backend with
`python -m gig.provider_setup save nvidia`. Local vision is the default.
Set `GIG_VISION_PROVIDER=nvidia` and restart the backend to send selected
camera frames for explicit visual questions to NVIDIA. Set
`GIG_CAPTURE_VISION_PROVIDER=nvidia` separately if saved photos should also
be sent for background description. Set `GIG_NVIDIA_LIVE_MODEL` and
`GIG_NVIDIA_CAPTURE_MODEL` to choose different models per task. Both fall
back to `GIG_NVIDIA_VISION_MODEL`, which defaults to
`nvidia/nemotron-3.5-super-vl-120b-a12b`. Provider failures fall back to the
local vision server. The API key stays in the backend's private app directory.

### Shared GIG supervisor

Install `requirements-agent-tools.txt` in the backend environment and set
`GIG_SUPERVISOR=1`. Point `GIG_SUPERVISOR_URL` at a tool-capable
OpenAI-compatible server such as llama.cpp with `--jinja`. The default endpoint
is `http://127.0.0.1:18767/v1`. Set `GIG_SUPERVISOR_MODEL` and, if needed,
`GIG_SUPERVISOR_KEY` to the model server’s values. Qwen3-4B-Instruct-2507 with
an 8192-token context is the validated Mac configuration. Tablet text, voice
transcripts, and the paired Telegram chat share SQLite history. App actions
use typed FastMCP tools and still enforce approval through Hey GIG. Telegram
has no live camera tool.

Spotify playlist routines use the AnythingMCP Spotify connector. Connect Spotify
in the gateway, publish the `spotify_start_playback` tool on the MCP server,
and set `GIG_SPOTIFY_PLAYBACK=1` on the Hey GIG backend. Spotify Premium and
an active playback device are required. Include a Spotify playlist link or URI
when creating the routine. Playback runs only when you start the saved routine.

Research reports and longer responses use Markdown on the desktop and
tablet, with a locally bundled markdown-it 15.0.3 renderer. Telegram uses
rich text where supported.

### Connectors and written routines

Open **Connectors** on the tablet for current setup status. To add an
[AnythingMCP](https://anythingmcp.com/guides/getting-started) gateway, publish a
scoped MCP server in AnythingMCP, configure read-only tools for it, and mint
a bearer token for that server. On the Hey GIG backend, set
`GIG_ANYTHINGMCP_URL` to its MCP endpoint (for example
`http://127.0.0.1:4000/mcp`), and set `GIG_ANYTHINGMCP_READ_TOOLS` to the
comma-separated names of operations Hey GIG may call. Store the token via
`python -m gig.provider_setup save anythingmcp` or use
`GIG_ANYTHINGMCP_TOKEN`. Remote endpoints require HTTPS. Optionally set
`GIG_ANYTHINGMCP_SETUP_URL` to your gateway dashboard. Restart the backend
and refresh **Connectors**. Hey GIG checks both the configured allowlist and
the gateway's read-only declaration before a tool can be used.

In **Automations → Routines**, name the routine and write its actions. Try
“Pause the camera and microphone, then open the library.” GIG previews the
ordered steps and the connectors they require. The preview stays available while you open Connectors.
Music steps use Spotify after setup. External lookups require a matching read-only AnythingMCP tool. The Connectors tab includes a searchable snapshot of the upstream catalog, and the Connect links open each provider’s setup guide. After the required connectors are ready, save the preview and select
**Run** when you want it to execute. Routines currently use manual starts.

### Send Telegram messages to contacts

Ask the recipient to open your existing Hey GIG Telegram bot and tap **Start**.
Hey GIG registers that private chat, and the contact can opt out with `/stop`.
Only the owner account can use the bot as the Hey GIG assistant.

Say “Tell @contact on Telegram that class moved to 4 PM,” or use **Approvals →
Telegram messages → Draft Telegram message**. Review the recipient and full text,
then approve. The backend sends the message using the registered numeric chat
ID and records Telegram’s receipt. Keep the Hey GIG backend running for the bot
to receive registrations and send approved messages.

### Shared Ask GIG conversation

The tablet and an optional private Telegram chat share saved conversation turns and active assistant drafts. On the backend, save your own private chat ID with `python -m gig.provider_setup save telegram-owner`. To find it before enabling the poller, send a message to your bot and run `python -m gig.provider_setup telegram-chats`. Then restart the backend and send a new message to the bot. Use one running backend for each bot. Setup skips messages sent before the first poll. PDF delivery uses its existing setup.

Integrations can read `GET /assistant/history` or send `POST /assistant/text` with a JSON body containing `command` and the header `X-GIG-Conversation: hey-gig-shared`. Both routes require the backend access token as a Bearer credential. Keep it server-side for third-party integrations. Delivery and call execution still use their existing approval flows.

Ask GIG answers greetings and capability questions directly. General questions
use the local chat model and workspace retrieval. In the paired private
Telegram chat, “give me the latest PDF” retrieves the newest saved PDF
as an attachment. “Make a PDF with Labish written on it” creates and returns
a searchable one-page PDF. “Upload that one” remembers the file discussed in
Telegram and queues it for approval on the tablet. After Drive confirms the
upload, GIG sends the link back to the paired private chat. “Get the latest
Drive upload” looks up confirmed uploads made through Hey GIG. The Drive
connection uses per-file access.

“Research about Gaurav Raj at JKLU” discovers public sources through
god-scrape’s Agent Reach web search. Hey GIG reads the pages, replies with
cited evidence, and saves the source passages in that Activity entry. If a
site blocks direct fetching, the reply labels any evidence obtained through
the public search index.
