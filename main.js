document.addEventListener('DOMContentLoaded', () => {
    const tabPdf = document.getElementById('tabPdf');
    const tabReveal = document.getElementById('tabReveal');
    const panelPdf = document.getElementById('panelPdf');
    const panelReveal = document.getElementById('panelReveal');

    function selectTool(tab, panel, otherTab, otherPanel) {
        tab.classList.add('is-active');
        tab.setAttribute('aria-selected', 'true');
        otherTab.classList.remove('is-active');
        otherTab.setAttribute('aria-selected', 'false');
        panel.hidden = false;
        otherPanel.hidden = true;
    }
    tabPdf.addEventListener('click', () => selectTool(tabPdf, panelPdf, tabReveal, panelReveal));
    tabReveal.addEventListener('click', () => selectTool(tabReveal, panelReveal, tabPdf, panelPdf));

    const dropzone = document.getElementById('dropzone');
    const fileInput = document.getElementById('pdfFileInput');
    const uploadContent = dropzone.querySelector('.upload-content');
    const fileInfo = document.getElementById('fileInfo');
    const selectedFileName = document.getElementById('selectedFileName');
    const btnRemoveFile = document.getElementById('btnRemoveFile');
    const form = document.getElementById('watermarkForm');
    const btnSubmit = document.getElementById('btnSubmit');
    const loadingOverlay = document.getElementById('loadingOverlay');
    const localIpAddress = document.getElementById('localIpAddress');
    const resultStatus = document.getElementById('resultStatus');
    const opacityRange = document.getElementById('opacityRange');
    const opacityValue = document.getElementById('opacityValue');
    const scaleRange = document.getElementById('scaleRange');
    const scaleValue = document.getElementById('scaleValue');
    const protectEdit = document.getElementById('protectEdit');
    const protectPassWrap = document.getElementById('protectPassWrap');
    const advancedToggle = document.getElementById('advancedToggle');
    const advancedFieldset = document.getElementById('advancedFieldset');
    const advancedFlag = document.getElementById('advancedFlag');
    const lockedSummary = document.getElementById('lockedSummary');
    const docType = document.getElementById('docType');
    const docInput = document.getElementById('docInput');
    const docLabel = document.getElementById('docLabel');
    const docHint = document.getElementById('docHint');

    let advancedOn = false;
    function applyAdvancedState() {
        advancedFieldset.disabled = !advancedOn;
        advancedFlag.value = advancedOn ? '1' : '0';
        advancedToggle.setAttribute('aria-pressed', String(advancedOn));
        advancedToggle.textContent = advancedOn
            ? 'Fechar opções avançadas'
            : 'Opções avançadas';
        lockedSummary.hidden = advancedOn;
        advancedToggle.classList.toggle('is-on', advancedOn);
    }
    advancedToggle.addEventListener('click', () => {
        advancedOn = !advancedOn;
        applyAdvancedState();
    });

    // O par rótulo/placeholder/ajuda acompanha o tipo de documento. O valor
    // continua livre: CPF é mascarado só na marca grande, o servidor cuida.
    const DOC_TEXT = {
        cpf: {
            label: 'CPF do comprador',
            placeholder: '123.456.789-00',
            hint: 'Na marca grande o CPF sai mascarado (<code>***.456.789-00</code>); nas marcas pequenas aparece completo, alternando com o nome.',
            inputmode: 'numeric',
        },
        email: {
            label: 'E-mail institucional',
            placeholder: 'nome@instituicao.edu.br',
            hint: 'O e-mail sai completo na marca grande e nas pequenas, alternando com o nome.',
            inputmode: 'email',
        },
    };
    function applyDocType() {
        const config = DOC_TEXT[docType.value] || DOC_TEXT.cpf;
        docLabel.textContent = config.label;
        docInput.placeholder = config.placeholder;
        docInput.inputMode = config.inputmode;
        docHint.innerHTML = config.hint;
    }
    docType.addEventListener('change', applyDocType);
    applyDocType();

    // Espelha a curva exponencial do backend: posição 0-100 -> opacidade real.
    const OP_MIN = 0.003;
    const OP_MAX = 0.30;
    function realOpacity(position) {
        return OP_MIN * Math.pow(OP_MAX / OP_MIN, position / 100);
    }
    function formatOpacity(position) {
        const pct = realOpacity(position) * 100;
        return `${pct < 10 ? pct.toFixed(1).replace('.', ',') : Math.round(pct)}%`;
    }

    opacityRange.addEventListener('input', () => {
        opacityValue.textContent = formatOpacity(Number(opacityRange.value));
    });
    scaleRange.addEventListener('input', () => {
        scaleValue.textContent = `${scaleRange.value}%`;
    });
    protectEdit.addEventListener('change', () => {
        protectPassWrap.hidden = !protectEdit.checked;
    });

    ['dragenter', 'dragover'].forEach((eventName) => {
        dropzone.addEventListener(eventName, (event) => {
            event.preventDefault();
            dropzone.classList.add('dragover');
        });
    });
    ['dragleave', 'drop'].forEach((eventName) => {
        dropzone.addEventListener(eventName, (event) => {
            event.preventDefault();
            dropzone.classList.remove('dragover');
        });
    });
    dropzone.addEventListener('drop', (event) => {
        handlePdfSelect(event.dataTransfer.files);
    });
    dropzone.addEventListener('click', (event) => {
        if (event.target !== btnRemoveFile) fileInput.click();
    });
    fileInput.addEventListener('change', () => {
        handlePdfSelect(fileInput.files);
    });
    btnRemoveFile.addEventListener('click', (event) => {
        event.stopPropagation();
        resetPdfSelection();
    });

    const MAX_FILES = 10;
    let selected = [];
    const btnAdd = document.getElementById('btnAdd');
    btnAdd.addEventListener('click', () => fileInput.click());
    function handlePdfSelect(list) {
        const all = Array.from(list);
        if (!all.length) return;
        const pdfs = all.filter((f) => f.name.toLowerCase().endsWith('.pdf') || f.type === 'application/pdf');
        if (pdfs.length < all.length) alert('Só PDFs são aceitos; os outros foram ignorados.');
        if (!pdfs.length) return;
        const same = (a, b) => a.name === b.name && a.size === b.size && a.lastModified === b.lastModified;
        const merged = selected.concat(pdfs.filter((f) => !selected.some((s) => same(s, f))));
        if (merged.length > MAX_FILES) alert(`Máximo de ${MAX_FILES} por vez; os excedentes ficaram de fora.`);
        selected = merged.slice(0, MAX_FILES);
        selectedFileName.innerText = selected.map((f) => f.name).join('\n');
        btnAdd.hidden = selected.length >= MAX_FILES;
        fileInput.value = '';
        uploadContent.style.display = 'none';
        fileInfo.style.display = 'flex';
        dropzone.style.borderColor = 'var(--secondary)';
    }

    function resetPdfSelection() {
        fileInput.value = '';
        selected = [];
        btnAdd.hidden = true;
        uploadContent.style.display = 'flex';
        fileInfo.style.display = 'none';
        dropzone.style.borderColor = 'var(--border)';
    }

    let worker = new Worker('worker.js?v=7');
    let engineReady = false;
    worker.onmessage = ({ data }) => {
        if (data.error) {
            worker.terminate();
            worker = null;
        }
        engineReady = !data.error;
    };
    worker.postMessage({ warm: true });
    function processOne(file, fields, onProgress) {
        worker = worker || new Worker('worker.js?v=7');
        return new Promise((resolve, reject) => {
            const fail = (message) => {
                worker.terminate();
                worker = null;
                engineReady = false;
                reject(new Error(message));
            };
            worker.onmessage = ({ data }) => {
                if (data.warm) {
                    engineReady = !data.error;
                    return;
                }
                engineReady = true;
                if (data.progress !== undefined) onProgress(data.progress);
                else if (data.error) fail(data.error);
                else resolve(data);
            };
            worker.onerror = () => fail('o processamento parou (sem internet ou pouca memória)');
            worker.postMessage({ file, form: fields });
        });
    }

    const results = document.createElement('div');
    resultStatus.after(results);
    let urls = [];

    function addRow(file) {
        const row = document.createElement('div');
        row.style.cssText = 'margin-top:14px;display:flex;flex-direction:column;gap:6px;overflow-wrap:anywhere';
        const name = document.createElement('span');
        name.textContent = file.name;
        const bar = document.createElement('progress');
        bar.max = 100;
        bar.value = 0;
        bar.style.width = '100%';
        const status = document.createElement('small');
        status.textContent = 'Na fila';
        row.append(name, bar, status);
        results.append(row);
        return { row, bar, status };
    }

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (!selected.length) {
            alert('Escolha pelo menos um PDF.');
            return;
        }
        const fields = Object.fromEntries(new FormData(form));
        delete fields.file;
        const files = selected.slice();
        const failed = [];
        btnSubmit.disabled = true;
        btnAdd.disabled = true;
        dropzone.style.pointerEvents = 'none';
        resultStatus.textContent = '';
        urls.forEach((url) => URL.revokeObjectURL(url));
        urls = [];
        results.textContent = '';
        const rows = files.map(addRow);
        for (const [i, file] of files.entries()) {
            const { row, bar, status } = rows[i];
            status.textContent = engineReady ? '0%' : 'Preparando…';
            try {
                const { pdf, summary } = await processOne(file, fields, (value) => {
                    bar.value = value;
                    status.textContent = value >= 95 ? 'Salvando...' : `${value}%`;
                });
                const url = URL.createObjectURL(new Blob([pdf], { type: 'application/pdf' }));
                urls.push(url);
                const link = document.createElement('a');
                link.href = url;
                link.download = `${file.name.replace(/\.pdf$/i, '')}_[Licenciado_${summary.safe_name}].pdf`;
                link.textContent = 'Download';
                link.className = 'btn-secondary';
                link.style.cssText = 'text-align:center;text-decoration:none';
                bar.value = 100;
                status.textContent = summary.failed ? `Pronto, mas ${summary.failed} página(s) falharam` : 'Pronto';
                row.append(link);
            } catch (error) {
                status.textContent = `Erro: ${error.message}`;
                failed.push(file);
            }
        }
        btnSubmit.disabled = false;
        btnAdd.disabled = false;
        dropzone.style.pointerEvents = '';
        resultStatus.textContent = `${files.length - failed.length} de ${files.length} PDF(s) prontos.`;
        resetPdfSelection();
        if (failed.length) handlePdfSelect(failed);
    });

    // Image revealing stays in this browser: image pixels never go to the server.
    const imageDropzone = document.getElementById('imageDropzone');
    const imageInput = document.getElementById('imageFileInput');
    const imageName = document.getElementById('imageFileName');
    const imagePrompt = document.getElementById('imagePrompt');
    const imageStatus = document.getElementById('imageStatus');
    const comparison = document.getElementById('imageComparison');
    const originalPreview = document.getElementById('originalPreview');
    const revealCanvas = document.getElementById('revealCanvas');
    const revealControls = document.getElementById('revealControls');
    const strengthRange = document.getElementById('strengthRange');
    const strengthValue = document.getElementById('strengthValue');
    const downloadButton = document.getElementById('downloadReveal');
    const resetButton = document.getElementById('resetReveal');
    const autoButton = document.getElementById('autoReveal');
    const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
    const MAX_IMAGE_PIXELS = 8_000_000;
    let activeImageUrl = null;
    let downloadUrl = null;
    let sourcePixels = null;
    let resultPixels = null;
    let imageWidth = 0;
    let imageHeight = 0;
    let lumaPlane = null;
    let bgGrid = null;
    let bgCols = 1;
    let bgRows = 1;
    let bgBlock = 1;

    ['dragenter', 'dragover'].forEach((eventName) => {
        imageDropzone.addEventListener(eventName, (event) => {
            event.preventDefault();
            imageDropzone.classList.add('dragover');
        });
    });
    ['dragleave', 'drop'].forEach((eventName) => {
        imageDropzone.addEventListener(eventName, (event) => {
            event.preventDefault();
            imageDropzone.classList.remove('dragover');
        });
    });
    imageDropzone.addEventListener('drop', (event) => {
        const file = event.dataTransfer.files[0];
        if (file) loadImage(file);
    });
    imageDropzone.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            imageInput.click();
        }
    });
    imageInput.addEventListener('change', () => {
        if (imageInput.files[0]) loadImage(imageInput.files[0]);
    });
    strengthRange.addEventListener('input', renderEnhancedImage);
    resetButton.addEventListener('click', () => {
        strengthRange.value = '55';
        renderEnhancedImage();
    });
    autoButton.addEventListener('click', () => {
        // A marca quase branca fica 1 nível abaixo do fundo local;
        // 106× joga esse nível para ~150, bem no meio do contraste.
        strengthRange.value = '106';
        renderEnhancedImage();
        setImageMessage('Preset para a marca quase branca do ZIP (passo de 1 nível). Ajuste se a iluminação da foto variar.');
    });
    downloadButton.addEventListener('click', downloadEnhancedImage);

    async function loadImage(file) {
        const allowed = ['image/jpeg', 'image/png', 'image/webp'];
        if (!allowed.includes(file.type)) {
            setImageMessage('Escolha uma imagem JPG, PNG ou WebP.');
            return;
        }
        if (file.size > MAX_IMAGE_BYTES) {
            setImageMessage('A imagem ultrapassa 15 MB. Escolha uma versão menor.');
            return;
        }
        if (activeImageUrl) URL.revokeObjectURL(activeImageUrl);
        activeImageUrl = URL.createObjectURL(file);
        setImageMessage('Abrindo imagem…');
        try {
            originalPreview.src = activeImageUrl;
            await originalPreview.decode();
            imageWidth = originalPreview.naturalWidth;
            imageHeight = originalPreview.naturalHeight;
            if (imageWidth * imageHeight > MAX_IMAGE_PIXELS) {
                clearLoadedImage();
                setImageMessage('A imagem tem mais de 8 megapixels. Reduza ou recorte antes de enviar.');
                return;
            }
            revealCanvas.width = imageWidth;
            revealCanvas.height = imageHeight;
            const context = revealCanvas.getContext('2d', { willReadFrequently: true });
            context.drawImage(originalPreview, 0, 0);
            sourcePixels = context.getImageData(0, 0, imageWidth, imageHeight).data;
            resultPixels = context.createImageData(imageWidth, imageHeight);
            buildLumaAndBackground();
            imageName.textContent = `${file.name} · ${imageWidth} × ${imageHeight}`;
            imageName.hidden = false;
            imagePrompt.textContent = 'Trocar imagem';
            comparison.hidden = false;
            revealControls.hidden = false;
            renderEnhancedImage();
        } catch (_) {
            clearLoadedImage();
            setImageMessage('Não consegui abrir essa imagem. Tente salvá-la como JPG ou PNG.');
        }
    }

    // A grade quase branca é SEMPRE mais escura que o fundo local (Multiply com
    // passo calibrado de 1 nível). Então o fundo de cada região é o brilho
    // máximo do entorno, e a amplificação é medida a partir dele — não de 255
    // fixo. Assim o mesmo preset funciona em página branca (#FFFFFF) e em
    // página cinza (#EFEFEF), onde a conta antiga estourava tudo para preto.
    function buildLumaAndBackground() {
        const total = imageWidth * imageHeight;
        lumaPlane = new Float32Array(total);
        for (let p = 0, i = 0; p < total; p++, i += 4) {
            lumaPlane[p] = 0.2126 * sourcePixels[i]
                + 0.7152 * sourcePixels[i + 1]
                + 0.0722 * sourcePixels[i + 2];
        }
        bgBlock = Math.max(12, Math.round(Math.min(imageWidth, imageHeight) / 24));
        bgCols = Math.max(1, Math.ceil(imageWidth / bgBlock));
        bgRows = Math.max(1, Math.ceil(imageHeight / bgBlock));
        let grid = new Float32Array(bgCols * bgRows);
        for (let gy = 0; gy < bgRows; gy++) {
            const y1 = Math.min(imageHeight, (gy + 1) * bgBlock);
            for (let gx = 0; gx < bgCols; gx++) {
                let peak = 0;
                const x0 = gx * bgBlock;
                const x1 = Math.min(imageWidth, x0 + bgBlock);
                for (let y = gy * bgBlock; y < y1; y++) {
                    const row = y * imageWidth;
                    for (let x = x0; x < x1; x++) {
                        if (lumaPlane[row + x] > peak) peak = lumaPlane[row + x];
                    }
                }
                grid[gy * bgCols + gx] = peak;
            }
        }
        grid = blurGrid(grid);
        bgGrid = blurGrid(grid);
    }

    function blurGrid(grid) {
        const out = new Float32Array(grid.length);
        for (let y = 0; y < bgRows; y++) {
            for (let x = 0; x < bgCols; x++) {
                let sum = 0;
                let count = 0;
                for (let ny = Math.max(0, y - 1); ny <= Math.min(bgRows - 1, y + 1); ny++) {
                    for (let nx = Math.max(0, x - 1); nx <= Math.min(bgCols - 1, x + 1); nx++) {
                        sum += grid[ny * bgCols + nx];
                        count++;
                    }
                }
                out[y * bgCols + x] = sum / count;
            }
        }
        return out;
    }

    function renderEnhancedImage() {
        if (!lumaPlane || !bgGrid || !resultPixels) return;
        const strength = Number(strengthRange.value);
        strengthValue.value = `${strength}×`;
        strengthValue.textContent = `${strength}×`;
        const output = resultPixels.data;
        const total = imageWidth * imageHeight;
        for (let p = 0, i = 0; p < total; p++, i += 4) {
            const gy = Math.min(bgRows - 1, (p / imageWidth / bgBlock) | 0);
            const gx = Math.min(bgCols - 1, ((p % imageWidth) / bgBlock) | 0);
            const anchor = bgGrid[gy * bgCols + gx];
            const amplified = Math.max(0, Math.min(
                255,
                Math.round(255 - (anchor - lumaPlane[p]) * strength)
            ));
            output[i] = amplified;
            output[i + 1] = amplified;
            output[i + 2] = amplified;
            output[i + 3] = sourcePixels[i + 3];
        }
        revealCanvas.getContext('2d').putImageData(resultPixels, 0, 0);
        downloadButton.disabled = false;
        setImageMessage('Realce aplicado. Ajuste a intensidade até a marca aparecer.');
    }

    function downloadEnhancedImage() {
        if (!sourcePixels) return;
        revealCanvas.toBlob((blob) => {
            if (!blob) {
                setImageMessage('Não consegui gerar a imagem. Tente reduzir a resolução.');
                return;
            }
            if (downloadUrl) URL.revokeObjectURL(downloadUrl);
            downloadUrl = URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = downloadUrl;
            link.download = 'imagem-marca-dagua-realçada.png';
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(() => {
                if (downloadUrl) URL.revokeObjectURL(downloadUrl);
                downloadUrl = null;
            }, 1500);
            setImageMessage('Imagem realçada baixada em PNG.');
        }, 'image/png');
    }

    function clearLoadedImage() {
        if (activeImageUrl) {
            URL.revokeObjectURL(activeImageUrl);
            activeImageUrl = null;
        }
        sourcePixels = null;
        resultPixels = null;
        lumaPlane = null;
        bgGrid = null;
        imageInput.value = '';
        comparison.hidden = true;
        revealControls.hidden = true;
        imageName.hidden = true;
        imagePrompt.textContent = 'Solte uma imagem aqui ou clique para escolher';
        originalPreview.removeAttribute('src');
        const context = revealCanvas.getContext('2d');
        context.clearRect(0, 0, revealCanvas.width, revealCanvas.height);
        revealCanvas.width = 0;
        revealCanvas.height = 0;
        downloadButton.disabled = true;
    }

    function setImageMessage(message) {
        imageStatus.textContent = message;
    }
});
