// Même règle que le serveur (ticket_annexes.ref_matches) : `ti1234` et `ti1234-<sujet>`, pas `ti12345`.
export function refMatches(branch: string, ref: string) {
  const [name, wanted] = [branch.toLowerCase(), ref.toLowerCase()];
  return name === wanted || name.startsWith(`${wanted}-`);
}

/** Dépôts GitLab du client cherchés par le premier mot du nom du projet : « CARITEL_V18 » → « caritel ». */
export function gitlabSearchTerm(projectName: string) {
  return projectName.toLowerCase().match(/[a-z0-9]{3,}/)?.[0] ?? "";
}
