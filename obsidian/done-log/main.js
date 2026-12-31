// Fetches the done log when Obsidian opens or comes back to the front, and writes one note per week.
// data.json holds the settings: { url, key, folder }. The key only opens the done log.
const { Notice, Plugin, requestUrl } = require('obsidian');

const NOTES = '## My notes';
const HINT = '%% Everything above "My notes" is rewritten. What you write below it stays. %%';
const GAP = 30 * 60 * 1000;
const WEEKS = 8, ALL = 520;

module.exports = class DoneLog extends Plugin {
  async onload() {
    this.last = 0;
    this.addCommand({ id: 'sync', name: 'Sync now', callback: () => this.sync(true) });
    this.app.workspace.onLayoutReady(() => this.sync(false));
    this.registerDomEvent(document, 'visibilitychange', () => {
      if (document.visibilityState === 'visible') this.sync(false);
    });
  }

  async sync(asked) {
    if (this.running || (!asked && Date.now() - this.last < GAP)) return;
    this.running = true;
    try {
      const { url, key, folder } = (await this.loadData()) || {};
      if (!url || !key || !folder) throw new Error('settings are missing');
      const old = this.app.vault.getFolderByPath(folder);
      const newest = old ? Math.max(0, ...old.children.map((f) => (f.stat ? f.stat.mtime : 0))) : 0;
      // After a long break, or the first time, everything
      const weeks = Date.now() - newest < (WEEKS - 2) * 7 * 86400000 ? WEEKS : ALL;
      const answer = await requestUrl({ url: `${url}/done-log?weeks=${weeks}`, headers: { 'X-Done-Key': key } });
      if (!old) await this.app.vault.createFolder(folder);
      let changed = 0;
      for (const note of answer.json.weeks) {
        if (/^\d{4}-W\d{2}$/.test(note.week)) changed += await this.write(`${folder}/${note.week}.md`, note);
      }
      this.last = Date.now();
      if (asked) new Notice(changed ? `Done log: ${changed} note${changed > 1 ? 's' : ''} updated` : 'Done log is up to date');
    } catch (error) {
      console.error('Done log:', error.message);
      if (asked) new Notice(`Done log failed: ${error.message}`);
    } finally {
      this.running = false;
    }
  }

  async write(path, note) {
    const file = this.app.vault.getFileByPath(path);
    if (!file) {
      if (!note.count) return 0;
      await this.app.vault.create(path, `${note.text}\n${HINT}\n\n${NOTES}\n`);
      return 1;
    }
    const before = await this.app.vault.read(file);
    const next = (text) => {
      const at = text.search(/^## My notes\s*$/m);
      return `${note.text}\n${HINT}\n\n${at < 0 ? `${NOTES}\n` : text.slice(at)}`;
    };
    if (next(before) === before) return 0;
    await this.app.vault.process(file, next);
    return 1;
  }
};
