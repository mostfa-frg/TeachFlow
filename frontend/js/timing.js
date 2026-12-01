// Store elapsed durations only, scoped to this browser and TeachFlow origin.
const workflowTiming = {
  labels: ['Course setup', 'Roadmap generation', 'Roadmap approval', 'Transcript review', 'Package approval', 'Assistant response'],
  samples(label) {
    try { return JSON.parse(localStorage.getItem('teachflow.timing.' + label) || '[]'); }
    catch { return []; }
  },
  finish(label, start) {
    const elapsed = Date.now() - start;
    if (!start || !Number.isFinite(elapsed) || elapsed < 0) return;
    try {
      const values = this.samples(label).concat(elapsed / 1000).slice(-100);
      localStorage.setItem('teachflow.timing.' + label, JSON.stringify(values));
    } catch { /* Timing storage is optional. */ }
  }
};
