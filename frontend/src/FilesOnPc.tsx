/** 5.5 (R217, R221; ADMIN, January 1, 2027): what the install and the voice job's way back remember is kept on ADMIN's own PC. In 6.1 it moves to Azure Storage. */
const KEEP = ['.r55-rollout', '.r55-voice-back'] as const

export function FilesOnPc() {
  return <section className="studio-card" aria-labelledby="files-on-pc">
    <h2 id="files-on-pc">Folders to keep on your PC</h2>
    <p>Never delete, move or change these two folders. They are in your user folder on the PC that you use for the install, and they appear when its scripts first run.</p>
    <ul>
      <li><strong>{KEEP[0]}</strong>: what the install has asked Azure to do, and what became of it.</li>
      <li><strong>{KEEP[1]}</strong>: every attempt to set the voice job back to five minutes.</li>
    </ul>
    <p className="muted">If one is missing or changed, the scripts stop and change nothing. Nothing that is running stops, and no video is lost.</p>
  </section>
}
