export async function boot(loadPyodide, indexURL, files, say) {
  say('Starting Python'); const py = await loadPyodide({indexURL, packages: [], env: {TZ: 'UTC', HOME: '/root'}});
  say('Loading packages'); await py.loadPackage(files.pkgs, {messageCallback: () => {}});
  py.FS.mkdir('/data'); py.FS.mkdir('/rec');
  py.unpackArchive(files.zip, 'zip', {extractDir: '/'});
  say('Starting Coeus'); await py.runPythonAsync(files.boot);
  const h = py.globals.get('handle');
  const conv = py.runPython(`
from pyodide.ffi import to_js
async def _h(m, u, hd, b):
    s, h, d = await handle(m, u, [tuple(x) for x in hd.to_py()], b.to_py().tobytes() if b else b"")
    return to_js([s, [list(x) for x in h], d])
_h`);
  let chain = Promise.resolve();
  return {py, call: (m, u, hd, b) => conv(m, u, hd, b)};
}
