import { test } from "node:test";
import assert from "node:assert/strict";
import { addToast } from "./toasts.ts";

test("the end of an action replaces its launch notification in place", () => {
  const launched = addToast([], { id: 1, kind: "success", message: "Action lancée : X", key: "job:7" });
  const other = addToast(launched, { id: 2, kind: "info", message: "Autre" });
  const ended = addToast(other, { id: 3, kind: "error", message: "Tâche en erreur : X", key: "job:7" });
  assert.deepEqual(
    ended.map((toast) => [toast.id, toast.kind, toast.message]),
    [
      [1, "error", "Tâche en erreur : X"],
      [2, "info", "Autre"],
    ],
  );
});

test("a repeated message is counted, not stacked", () => {
  const once = addToast([], { id: 1, kind: "error", message: "Boum" });
  const twice = addToast(once, { id: 2, kind: "error", message: "Boum" });
  assert.equal(twice.length, 1);
  assert.equal(twice[0].count, 2);
});
