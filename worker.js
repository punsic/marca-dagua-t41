const BASE = 'https://cdn.jsdelivr.net/pyodide/v0.28.3/full/';
importScripts(BASE + 'pyodide.js');

const ready = (async () => {
    const py = await loadPyodide({ indexURL: BASE });
    await py.loadPackage(['micropip', 'fonttools', 'cryptography', 'pillow', 'charset-normalizer']);
    await py.pyimport('micropip').install(['pypdf==6.1.1', 'reportlab==4.4.4']);
    py.FS.mkdirTree('/app/assets/fonts');
    for (const path of ['engine.py', 'assets/fonts/Vera.ttf', 'assets/fonts/VeraBd.ttf']) {
        const res = await fetch(path, { cache: 'no-cache' });
        if (!res.ok) throw new Error('Arquivo faltando no site: ' + path);
        py.FS.writeFile('/app/' + path, new Uint8Array(await res.arrayBuffer()));
    }
    py.runPython("import sys; sys.path.insert(0, '/app'); import engine");
    return py;
})();

onmessage = async ({ data }) => {
    if (data.warm) {
        try {
            await ready;
            postMessage({ warm: true });
        } catch (error) {
            postMessage({ warm: true, error: String(error.message || error) });
        }
        return;
    }
    try {
        const py = await ready;
        postMessage({ progress: 5 });
        py.FS.writeFile('/tmp/in.pdf', new Uint8Array(await data.file.arrayBuffer()));
        const run = py.globals.get('engine').run;
        const summary = JSON.parse(run(JSON.stringify(data.form), '/tmp/in.pdf', '/tmp/out.pdf',
            (done, total) => postMessage({ progress: 10 + Math.round((85 * done) / total) })));
        const pdf = py.FS.readFile('/tmp/out.pdf');
        py.FS.unlink('/tmp/in.pdf');
        py.FS.unlink('/tmp/out.pdf');
        py.runPython('import gc; gc.collect()');
        postMessage({ summary, pdf }, [pdf.buffer]);
    } catch (error) {
        const lines = String(error.message || error).trim().split('\n');
        postMessage({ error: lines[lines.length - 1] });
    }
};
