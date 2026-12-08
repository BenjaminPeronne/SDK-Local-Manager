import { test } from "node:test";
import assert from "node:assert/strict";
import { splitJobError } from "./job-error.ts";

test("an Odoo failure keeps the readable error and the probable cause apart", () => {
  const message =
    "Erreur d'Odoo (code des modules ou données de la base, pas le gestionnaire) : La commande Odoo a échoué avec " +
    'le code 255. Dernière erreur Odoo : odoo.exceptions.UserError: Impossible d\'installer le module "mcp_server" ' +
    "(installed: 1.9.11) Cause probable : le module demande « authlib>=1.6.12,<1.7.0 ». Mets cette ligne, puis relance.";

  const parts = splitJobError(message);

  assert.equal(parts.source, "odoo");
  assert.equal(parts.summary, 'Impossible d\'installer le module "mcp_server" (installed: 1.9.11)');
  assert.equal(
    parts.cause,
    "Cause probable : le module demande « authlib>=1.6.12,<1.7.0 ». Mets cette ligne, puis relance.",
  );
  assert.equal(parts.detail, message);
});

test("a manager failure without Odoo error is shown whole", () => {
  const parts = splitJobError("Erreur du gestionnaire : Espace disque insuffisant.");

  assert.deepEqual(parts, { source: "manager", summary: "Espace disque insuffisant.", cause: "", detail: "" });
});
