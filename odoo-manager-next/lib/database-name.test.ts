import assert from "node:assert/strict";
import { test } from "node:test";
import { databaseNameError, databaseNameFromBackupFile } from "./database-name.ts";

test("validates names using the backend byte and path rules and known databases", () => {
  assert.equal(databaseNameError("Client recette_1"), "");
  assert.equal(databaseNameError("é".repeat(31)), "");
  for (const name of ["", " a", "a ", ".", "..", "a/b", "a\\b", "a\n", "é".repeat(32)]) {
    assert.notEqual(databaseNameError(name), "", name);
  }
  assert.notEqual(databaseNameError("client", ["client"]), "");
  assert.equal(databaseNameError("Client", ["client"]), "");
});

test("proposes the backed-up database name from an Odoo backup file name", () => {
  assert.equal(databaseNameFromBackupFile("client_2026-11-30_10-20-30.zip"), "client");
  assert.equal(databaseNameFromBackupFile("caritel_master__2026-11-30.zip"), "caritel_master");
  assert.equal(databaseNameFromBackupFile("Sauvegarde Client (1).zip"), "Sauvegarde_Client_1");
  assert.equal(databaseNameFromBackupFile("client.zip", ["client"]), "client_copie");
  assert.equal(databaseNameFromBackupFile("client.zip", ["client", "client_copie"]), "client_copie2");
  assert.equal(databaseNameFromBackupFile(".zip"), "base_restauree");
});
