//@input Component.Text maneuverText {"hint":"One prominent arrow and the next direction."}
//@input Component.Text distanceText {"hint":"The step distance and route ETA."}
//@input Component.Text modeText {"hint":"A visible replay label above the instruction."}
//@input Asset.Texture replayVideo {"hint":"Optional Pi clip also assigned to the background Image."}
//@input string timelineJson = "" {"widget":"text_area","hint":"Optional JSON array with at_seconds and Hey GIG navigation events."}

const defaultTimeline = [
    { at_seconds: 0, maneuver: "TURN_LEFT", distance_meters: 40, duration_seconds: 360,
        instruction: "Turn left at the courtyard", mode: "replay" },
    { at_seconds: 5, maneuver: "STRAIGHT", distance_meters: 120, duration_seconds: 300,
        instruction: "Continue along the main path", mode: "replay" },
    { at_seconds: 10, maneuver: "TURN_RIGHT", distance_meters: 25, duration_seconds: 60,
        instruction: "Turn right toward the library", mode: "replay" },
];
const arrows = {
    TURN_SLIGHT_LEFT: "↖", TURN_LEFT: "←", TURN_SHARP_LEFT: "←", UTURN_LEFT: "↶",
    RAMP_LEFT: "↖", FORK_LEFT: "↖", ROUNDABOUT_LEFT: "↶",
    TURN_SLIGHT_RIGHT: "↗", TURN_RIGHT: "→", TURN_SHARP_RIGHT: "→", UTURN_RIGHT: "↷",
    RAMP_RIGHT: "↗", FORK_RIGHT: "↗", ROUNDABOUT_RIGHT: "↷",
    STRAIGHT: "↑",
};
const replaySeconds = 15;

let timeline;
let replayStart;
let videoControl;
let previousEvent;
let previousStatus;

function parseTimeline(value) {
    const parsed = value ? JSON.parse(value) : defaultTimeline;
    if (!Array.isArray(parsed) || !parsed.length || parsed.length > 100) {
        throw new Error("Use 1–100 replay events.");
    }
    let previousTime = -1;
    for (const item of parsed) {
        if (!item || !Number.isFinite(item.at_seconds) || item.at_seconds < 0 ||
            item.at_seconds <= previousTime || item.mode !== "replay" ||
            typeof item.instruction !== "string" || !item.instruction.trim() ||
            item.instruction.length > 120) {
            throw new Error("Each event must have an increasing timestamp, replay mode, and a short instruction.");
        }
        previousTime = item.at_seconds;
    }
    if (parsed[0].at_seconds !== 0) {
        throw new Error("The first event must start at zero seconds.");
    }
    return parsed;
}

function applyEvent(item) {
    const arrow = Object.prototype.hasOwnProperty.call(arrows, item.maneuver) ? arrows[item.maneuver] : "";
    const distance = Number.isFinite(item.distance_meters) && item.distance_meters > 0
        ? (item.distance_meters < 1000
            ? Math.round(item.distance_meters) + " m"
            : (item.distance_meters / 1000).toFixed(1) + " km")
        : "";
    const eta = Number.isFinite(item.duration_seconds) && item.duration_seconds > 0
        ? Math.ceil(item.duration_seconds / 60) + " min ETA"
        : "";
    script.maneuverText.text = [arrow, item.instruction].filter(Boolean).join("  ");
    script.distanceText.text = [distance, eta].filter(Boolean).join("    ");
}

function setStatus(status) {
    if (status !== previousStatus) {
        script.modeText.text = status;
        previousStatus = status;
    }
}

function updateReplay() {
    if (videoControl && !videoControl.isPlaybackReady) {
        setStatus("Route replay loading");
        return;
    }
    const cycleLength = Math.max(replaySeconds, timeline[timeline.length - 1].at_seconds + 1);
    const seconds = videoControl ? videoControl.currentTime : (getTime() - replayStart) % cycleLength;
    if (videoControl && videoControl.duration <= timeline[timeline.length - 1].at_seconds) {
        setStatus("Replay clip too short");
        return;
    }
    setStatus("Route replay");
    let event = timeline[0];
    for (const candidate of timeline) {
        if (candidate.at_seconds > seconds) break;
        event = candidate;
    }
    if (event !== previousEvent) {
        applyEvent(event);
        previousEvent = event;
    }
}

script.createEvent("OnStartEvent").bind(function () {
    if (!script.maneuverText || !script.distanceText || !script.modeText) {
        print("Hey GIG navigation: Set Maneuver Text, Distance Text and Mode Text on the script.");
        return;
    }
    script.maneuverText.text = "";
    script.distanceText.text = "";
    try {
        timeline = parseTimeline(script.timelineJson);
    } catch (error) {
        setStatus("Route replay unavailable");
        print("Hey GIG navigation: " + error.message);
        return;
    }
    replayStart = getTime();
    if (script.replayVideo) {
        videoControl = script.replayVideo.control;
        if (!videoControl || typeof videoControl.play !== "function") {
            setStatus("Route replay unavailable");
            print("Hey GIG navigation: Replay Video must be a Video Texture.");
            return;
        }
        videoControl.volume = 0;
        videoControl.play(-1);
    }
    updateReplay();
    script.createEvent("UpdateEvent").bind(updateReplay);
});
