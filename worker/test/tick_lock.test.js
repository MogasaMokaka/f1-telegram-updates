import test from "node:test";
import assert from "node:assert/strict";
import { LiveWatcherDO } from "../src/live_watcher.js";

function makeMemoryStorage() {
  const map = new Map();
  let alarm = null;
  return {
    async get(k) {
      return map.get(k);
    },
    async put(k, v) {
      map.set(k, v);
    },
    async delete(k) {
      map.delete(k);
    },
    async getAlarm() {
      return alarm;
    },
    async setAlarm(ms) {
      alarm = ms;
    },
    _map: map,
  };
}

test("LiveWatcherDO /ensure never runs a concurrent tick while tickRunningAt lock is active", async () => {
  const storage = makeMemoryStorage();
  await storage.put("tickRunningAt", Date.now());
  await storage.put("lastStatus", { mode: "sleep", lastTickAt: "2026-12-25T10:00:00Z" });
  const doInst = new LiveWatcherDO({ storage }, {});
  const res = await doInst.fetch(new Request("https://do/ensure", { method: "POST" }));
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.skipped, true);
  assert.equal(body.reason, "tick_in_progress");
});

test("LiveWatcherDO /ensure only re-arms alarm without invoking a tick directly", async () => {
  const storage = makeMemoryStorage();
  const doInst = new LiveWatcherDO({ storage }, {});
  const res = await doInst.fetch(new Request("https://do/ensure", { method: "POST" }));
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.armed, true);
  assert.ok(body.nextAlarmMs > Date.now());
  assert.ok((await storage.getAlarm()) > Date.now());
});
