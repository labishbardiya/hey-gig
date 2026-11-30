# Hey GIG navigation on SPECS

This prototype presents the next turn in a head-locked HUD. The Android companion provides live routing. The Lens consumes the same maneuver fields and replays a timed sequence over a local Pi clip or the simulator environment.

## Capture or prepare the camera clip

Record a safe walking segment with the Pi camera connected and the companion camera running. The command reads the existing authenticated Mac loopback endpoint and writes a local 15-second MP4. The clip contains no audio and the recorder stops if the camera preview is paused. Keep the MP4 outside the source repository.

```sh
python3 lens/navigation/record_pi_clip.py ~/Movies/hey-gig-walk.mp4
```

To prepare an existing Pi recording for Lens Studio import, pass `--input /path/to/walk.mov` and a fresh output path. The command creates an H.264 MP4 at 960 × 544, within Snap’s dimensions and file-size limits. If the Pi is unavailable, leave the video input empty to rehearse in an Interactive Preview environment. [Snap Video Texture requirements](https://docs.lensstudio.com/develop/foundation/lens-studio-workflow/assets-pipeline/video)

## Assemble the Lens in Lens Studio

1. In Lens Studio 5.25 or later, create a new **SPECS 27 Base Template** project. Select **SPECS 27** in the Preview panel. Keep its main camera. [SPECS setup](https://docs.lensstudio.com/get-started/set-up/set-up-lens-studio-for-specs)
2. Set up a **Canvas** in front of the main camera with the Interaction Kit **Headlock** component. Place it high enough to leave the center of view clear. Under the Canvas, add three **Screen Text** objects. Use the top one for the replay label, the large one for the maneuver, and the small one for distance and ETA. Use white for the main instruction and the companion’s periwinkle accent `#B8C1FF` for distance and ETA. Check the placement by moving the simulated view. [Headlock](https://docs.lensstudio.com/develop/frameworks/interaction-kit/anchor-dynamics) · [Canvas](https://docs.lensstudio.com/develop/foundation/lens-studio-workflow/scene-set-up/canvas-component)
3. Import `HeyGigNavigation.js` and attach it to the Canvas or an enabled controller object. Bind **Maneuver Text**, **Distance Text**, and **Mode Text** to the three Text components. The default sequence is left turn, straight, then right turn, with transitions at 5 and 10 seconds.
4. For the recorded-camera demo, import the MP4. Place a **Screen Image** behind the text, assign the video texture, and set the stretch mode to fit. Bind the same texture to the script’s **Replay Video** input so the arrow and instructions follow the video playhead. Disable the simulated device display in the Preview panel when presenting the composite so the clip appears at its authored brightness. [SPECS Preview controls](https://docs.lensstudio.com/develop/foundation/lens-studio-workflow/previewing-your-lens)
5. Restart the Lens, check the transitions, and record the preview. Present the result as **Route replay**. SPECS 27 Preview accepts webcams or simulated environments as background inputs. The local MP4 must be imported as a texture in the project.

## Shared event fields

Android’s `hey-gig-navigation` event publishes the same HUD data used by the Lens script. For example:

```json
{
  "maneuver": "TURN_LEFT",
  "distance_meters": 40,
  "duration_seconds": 360,
  "instruction": "Turn left at the courtyard",
  "mode": "replay"
}
```

The Lens’s **Timeline Json** input accepts an array of these objects with `at_seconds` added for video timing. Start at zero, keep timestamps increasing, use replay mode, and place the last event before the end of the clip. The built-in sequence uses example route data, so choose timestamps and instructions that match any footage you present. The label stays **Route replay**. The fixed HUD demonstrates the display without using the video to estimate the wearer’s location or anchor arrows to the walkway.

Run `node --test lens/navigation/HeyGigNavigation.test.cjs` to check the Lens script with mocked Lens runtime bindings. Preview the assembled scene on your Mac to check placement and font rendering.
