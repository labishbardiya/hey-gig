const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const source = readFileSync(join(__dirname, "HeyGigNavigation.js"), "utf8");

function startLens(inputs = {}) {
    const events = new Map();
    const script = {
        maneuverText: { text: "Placeholder" },
        distanceText: { text: "Placeholder" },
        modeText: { text: "Placeholder" },
        createEvent: name => ({ bind: callback => events.set(name, callback) }),
        ...inputs,
    };
    let seconds = 0;
    runInNewContext(source, { script, getTime: () => seconds, print: () => {} });
    events.get("OnStartEvent")();
    return {
        script,
        tick: time => {
            seconds = time;
            events.get("UpdateEvent")?.();
        },
    };
}

test("time-based simulator advances through the default sequence and loops", () => {
    const lens = startLens();
    assert.equal(lens.script.modeText.text, "Route replay");
    assert.match(lens.script.maneuverText.text, /^←/);
    assert.equal(lens.script.distanceText.text, "40 m    6 min ETA");
    lens.tick(5);
    assert.match(lens.script.maneuverText.text, /^↑/);
    lens.tick(10);
    assert.match(lens.script.maneuverText.text, /^→/);
    lens.tick(15);
    assert.match(lens.script.maneuverText.text, /^←/);
});

test("video drives the HUD from its playhead and an unavailable clip stays labeled", () => {
    const playback = { currentTime: 0, duration: 15, volume: 1, isPlaybackReady: false,
        play(count) { assert.equal(count, -1); } };
    const lens = startLens({ replayVideo: { control: playback } });
    assert.equal(playback.volume, 0);
    assert.equal(lens.script.modeText.text, "Route replay loading");
    playback.isPlaybackReady = true;
    playback.currentTime = 12;
    lens.tick(3);
    assert.match(lens.script.maneuverText.text, /^→/);
    playback.currentTime = 5;
    lens.tick(10);
    assert.match(lens.script.maneuverText.text, /^↑/);
});

test("does not present a live event as replay guidance", () => {
    const lens = startLens({ timelineJson: JSON.stringify([{ at_seconds: 0, mode: "live",
        instruction: "Turn left" }]) });
    assert.equal(lens.script.modeText.text, "Route replay unavailable");
    assert.equal(lens.script.maneuverText.text, "");
});
