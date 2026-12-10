import { test } from "node:test";
import assert from "node:assert/strict";
import { gitlabSearchTerm, refMatches } from "./ticket-branches.ts";

test("la référence trouve sa branche et ses variantes avec sujet, sans tenir compte de la casse", () => {
  assert.ok(refMatches("TI21763", "ti21763"));
  assert.ok(refMatches("ti21763-remise-client", "TI21763"));
  assert.ok(!refMatches("ti217634", "ti21763"));
  assert.ok(!refMatches("master", "ti21763"));
});

test("les dépôts GitLab sont cherchés par le premier mot du projet", () => {
  assert.equal(gitlabSearchTerm("SECURIDOM"), "securidom");
  assert.equal(gitlabSearchTerm("CARITEL_V18"), "caritel");
  assert.equal(gitlabSearchTerm("sodial-v20-livraison"), "sodial");
  assert.equal(gitlabSearchTerm("ab"), "");
});
