// Prefer clipboard items: some browsers don't expose pasted bitmaps in files.
export function imageFiles(transfer) {
  const items = [...(transfer?.items || [])]
    .filter((item) => item.kind === 'file' && item.type.startsWith('image/'))
    .map((item) => item.getAsFile()).filter(Boolean);
  return items.length ? items : [...(transfer?.files || [])].filter((file) => file.type.startsWith('image/'));
}

export function cropPixels(width, height, edges) {
  const left = Math.round(width * edges.left / 100);
  const top = Math.round(height * edges.top / 100);
  const right = Math.round(width * (1 - edges.right / 100));
  const bottom = Math.round(height * (1 - edges.bottom / 100));
  return { x: left, y: top, width: Math.max(1, right - left), height: Math.max(1, bottom - top) };
}

export async function cropImage(blob) {
  const dialog = document.querySelector('#crop-dialog');
  const canvas = dialog.querySelector('canvas');
  const context = canvas.getContext('2d');
  if (!context) throw new Error('Image cropping is unavailable in this browser.');
  const image = new Image();
  const url = URL.createObjectURL(blob);
  try {
    image.src = url;
    await image.decode();
    const scale = Math.min(1, 800 / image.naturalWidth, 400 / image.naturalHeight);
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    let edges = { left: 0, top: 0, right: 0, bottom: 0 };
    let start = null;
    const inputs = [...dialog.querySelectorAll('[data-crop-edge]')];
    const error = dialog.querySelector('[data-crop-error]');
    const apply = dialog.querySelector('[data-crop-apply]');
    const cancel = dialog.querySelector('[data-crop-cancel]');
    const reset = dialog.querySelector('[data-crop-reset]');
    const cleanups = [];
    const listen = (element, type, fn) => {
      element.addEventListener(type, fn);
      cleanups.push(() => element.removeEventListener(type, fn));
    };
    function draw() {
      context.clearRect(0, 0, canvas.width, canvas.height);
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      const crop = cropPixels(canvas.width, canvas.height, edges);
      context.fillStyle = '#0009';
      context.beginPath();
      context.rect(0, 0, canvas.width, canvas.height);
      context.rect(crop.x, crop.y, crop.width, crop.height);
      context.fill('evenodd');
      context.strokeStyle = '#fff';
      context.lineWidth = 2;
      context.strokeRect(crop.x + 1, crop.y + 1, Math.max(0, crop.width - 2), Math.max(0, crop.height - 2));
      inputs.forEach((input) => {
        input.value = edges[input.dataset.cropEdge];
        input.nextElementSibling.value = `${Math.round(Number(input.value))}%`;
      });
      const pixels = cropPixels(image.naturalWidth, image.naturalHeight, edges);
      dialog.querySelector('[data-crop-size]').textContent = `${pixels.width} × ${pixels.height} px`;
    }
    function point(event) {
      const rect = canvas.getBoundingClientRect();
      return { x: Math.max(0, Math.min(100, (event.clientX - rect.left) / rect.width * 100)),
        y: Math.max(0, Math.min(100, (event.clientY - rect.top) / rect.height * 100)) };
    }
    return await new Promise((resolve) => {
      let result = null;
      listen(dialog, 'close', () => {
        cleanups.forEach((cleanup) => cleanup());
        resolve(result);
      });
      listen(cancel, 'click', () => dialog.close());
      listen(dialog, 'cancel', (event) => { if (apply.disabled) event.preventDefault(); });
      listen(reset, 'click', () => { edges = { left: 0, top: 0, right: 0, bottom: 0 }; draw(); });
      for (const input of inputs) listen(input, 'input', () => {
        const edge = input.dataset.cropEdge;
        const opposite = { left: 'right', right: 'left', top: 'bottom', bottom: 'top' }[edge];
        edges[edge] = Math.max(0, Math.min(Number(input.value), 99 - edges[opposite]));
        draw();
      });
      listen(canvas, 'pointerdown', (event) => {
        if (event.button !== 0) return;
        start = point(event);
        canvas.setPointerCapture(event.pointerId);
      });
      listen(canvas, 'pointermove', (event) => {
        if (!start) return;
        const end = point(event);
        // Keep the current crop on a click; dragging creates a new selection.
        if (Math.abs(end.x - start.x) < 1 || Math.abs(end.y - start.y) < 1) return;
        edges = { left: Math.min(start.x, end.x), top: Math.min(start.y, end.y),
          right: 100 - Math.max(start.x, end.x), bottom: 100 - Math.max(start.y, end.y) };
        draw();
      });
      listen(canvas, 'pointerup', () => { start = null; });
      listen(canvas, 'pointercancel', () => { start = null; });
      listen(apply, 'click', async () => {
        apply.disabled = true;
        cancel.disabled = true;
        error.textContent = '';
        const crop = cropPixels(image.naturalWidth, image.naturalHeight, edges);
        const output = document.createElement('canvas');
        output.width = crop.width;
        output.height = crop.height;
        try {
          const outputContext = output.getContext('2d');
          if (!outputContext) throw new Error('Could not prepare the cropped image.');
          outputContext.drawImage(image, crop.x, crop.y, crop.width, crop.height, 0, 0, crop.width, crop.height);
          const type = ['image/jpeg', 'image/webp'].includes(blob.type) ? blob.type : 'image/png';
          const cropped = await new Promise((done) => output.toBlob(done, type, 0.92));
          if (!cropped) throw new Error('Could not prepare the cropped image.');
          result = new File([cropped], `cropped-image.${{ 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/png': 'png' }[type]}`, { type });
          dialog.close();
        } catch (failure) {
          error.textContent = failure.message;
        } finally {
          apply.disabled = false;
          cancel.disabled = false;
          output.width = output.height = 0;
        }
      });
      error.textContent = '';
      draw();
      dialog.showModal();
    });
  } finally {
    URL.revokeObjectURL(url);
    image.src = '';
    canvas.width = canvas.height = 0;
  }
}
