export const JOB_OUTPUT_LIMIT = 120_000;

// Au-delà, la remise en page de tout le texte à chaque mise à jour se sent ; « Copier » garde tout.
const DISPLAYED_OUTPUT_LINES = 1000;

export function lastOutputLines(content: string, limit = DISPLAYED_OUTPUT_LINES) {
  let index = content.length;
  for (let count = 0; count < limit; count += 1) {
    index = content.lastIndexOf("\n", index - 1);
    if (index <= 0) return content;
  }
  return `… début masqué : seules les ${limit} dernières lignes sont affichées, « Copier » garde tout.\n${content.slice(index + 1)}`;
}

export type JobOutputCache = Map<number, { output: string; total: number }>;

type IncrementalJob = {
  id: number;
  output?: string;
  // Présents sur le job détaillé : output_from > 0 signifie que `output` n'est que la suite.
  output_from?: number;
  output_total?: number;
};

// Recompose la sortie du job suivi à partir des suites envoyées par /api/jobs?output_from=N.
export function mergeIncrementalJobOutput<T extends IncrementalJob>(items: T[], cache: JobOutputCache): T[] {
  return items.map((job) => {
    if (job.output_from === undefined) return job;
    const cached = cache.get(job.id);
    let output = job.output || "";
    if (job.output_from > 0) {
      if (!cached || cached.total !== job.output_from) {
        // Suite inutilisable (autre rafraîchissement entre-temps) : la prochaine requête redemande tout.
        cache.delete(job.id);
        return { ...job, output: cached?.output ?? "" };
      }
      output = (cached.output + output).slice(-JOB_OUTPUT_LIMIT);
    }
    cache.clear();
    cache.set(job.id, { output, total: job.output_total ?? output.length });
    return { ...job, output };
  });
}
