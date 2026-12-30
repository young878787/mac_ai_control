// 預覽動畫：用軟體把模型畫成 APNG（瀏覽器直接開），讓使用者判斷「好」或「不要」。
// 只是看動作用的近似畫面：貼圖縮成 1/4、最近點取樣、沒有反鋸齒，和正式的 WebGL 畫面不同。
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';

const SHRINK = 4;                               // 貼圖縮小倍率
const WIDTH = 340, HEIGHT = 440, SCALE = 0.8;   // 出場高度 420 px 的座標系，再乘上 SCALE 輸出
const BACKGROUND = 235;
const SIGNATURE = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);

/** 讀 8 位元的 PNG，縮成 1/shrink 的 RGBA */
function readTexture(file, shrink) {
  const bytes = fs.readFileSync(file), data = [];
  let width = 0, height = 0, color = 0, palette = null, alpha = null;
  for (let p = 8; p < bytes.length;) {
    const size = bytes.readUInt32BE(p), type = bytes.toString('latin1', p + 4, p + 8), body = bytes.subarray(p + 8, p + 8 + size);
    if (type === 'IHDR') {
      width = body.readUInt32BE(0); height = body.readUInt32BE(4); color = body[9];
      if (body[8] !== 8 || body[12]) throw new Error(`只支援 8 位元、沒有交錯的 PNG：${file}`);
    } else if (type === 'IDAT') data.push(body); else if (type === 'PLTE') palette = body; else if (type === 'tRNS') alpha = body;
    p += 12 + size;
  }
  const channels = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 }[color], raw = zlib.inflateSync(Buffer.concat(data)), stride = width * channels;
  const w = Math.floor(width / shrink), h = Math.floor(height / shrink), out = new Uint8Array(w * h * 4);
  let above = new Uint8Array(stride), row = new Uint8Array(stride);
  for (let y = 0; y < h * shrink; y++) {
    const start = y * (stride + 1) + 1, filter = raw[start - 1];
    for (let i = 0; i < stride; i++) {
      const left = i >= channels ? row[i - channels] : 0, up = above[i], corner = i >= channels ? above[i - channels] : 0;
      let guess = 0;
      if (filter === 1) guess = left; else if (filter === 2) guess = up; else if (filter === 3) guess = (left + up) >> 1;
      else if (filter === 4) {
        const e = left + up - corner, a = Math.abs(e - left), b = Math.abs(e - up), c = Math.abs(e - corner);
        guess = a <= b && a <= c ? left : b <= c ? up : corner;
      }
      row[i] = raw[start + i] + guess;
    }
    if (y % shrink === 0) for (let x = 0; x < w; x++) {
      const k = x * shrink * channels, z = (y / shrink * w + x) * 4;
      if (palette) { const c = row[k]; out[z] = palette[c * 3]; out[z + 1] = palette[c * 3 + 1]; out[z + 2] = palette[c * 3 + 2]; out[z + 3] = alpha && c < alpha.length ? alpha[c] : 255; }
      else { const grey = channels < 3; out[z] = row[k]; out[z + 1] = row[k + (grey ? 0 : 1)]; out[z + 2] = row[k + (grey ? 0 : 2)]; out[z + 3] = channels === 4 ? row[k + 3] : channels === 2 ? row[k + 1] : 255; }
    }
    [above, row] = [row, above];
  }
  return { w, h, data: out };
}

/** 回傳 draw()：把 Core 目前的姿勢畫成 { width, height, rgb } */
export function createPainter({ dir, settings, raw, rig, pxPerUnit }) {
  const textures = settings.FileReferences.Textures.map(t => readTexture(path.join(dir, t), SHRINK)), d = raw.drawables, canvas = raw.canvasinfo;
  const width = Math.round(WIDTH * SCALE), height = Math.round(HEIGHT * SCALE), px = pxPerUnit * SCALE, region = rig.layout.region;
  const left = (region.x + region.w / 2) / 2048 * canvas.CanvasWidth, unit = canvas.PixelsPerUnit;
  const centerX = (left - canvas.CanvasOriginX) / unit, topY = (canvas.CanvasOriginY - region.y / 2048 * canvas.CanvasWidth) / unit;
  const orders = () => d.renderOrders ?? raw.renderOrders ?? d.drawOrders;

  /** 逐像素畫一個部位：put(像素索引, 貼圖, 貼圖位移) */
  function raster(i, put) {
    const v = d.vertexPositions[i], uv = d.vertexUvs[i], t = d.indices[i], texture = textures[d.textureIndices[i]];
    const X = (k) => width / 2 + (v[k * 2] - centerX) * px, Y = (k) => (topY - v[k * 2 + 1]) * px + 12 * SCALE;
    for (let k = 0; k < t.length; k += 3) {
      const a = t[k], b = t[k + 1], c = t[k + 2], ax = X(a), ay = Y(a), bx = X(b), by = Y(b), cx = X(c), cy = Y(c);
      const area = (bx - ax) * (cy - ay) - (cx - ax) * (by - ay);
      if (Math.abs(area) < 1e-9) continue;
      const x0 = Math.max(0, Math.ceil(Math.min(ax, bx, cx))), x1 = Math.min(width - 1, Math.floor(Math.max(ax, bx, cx)));
      const y0 = Math.max(0, Math.ceil(Math.min(ay, by, cy))), y1 = Math.min(height - 1, Math.floor(Math.max(ay, by, cy)));
      for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) {
        const w2 = ((bx - ax) * (y - ay) - (x - ax) * (by - ay)) / area, w1 = ((x - ax) * (cy - ay) - (cx - ax) * (y - ay)) / area, w0 = 1 - w1 - w2;
        if (w0 < 0 || w1 < 0 || w2 < 0) continue;
        const u = w0 * uv[a * 2] + w1 * uv[b * 2] + w2 * uv[c * 2], q = 1 - (w0 * uv[a * 2 + 1] + w1 * uv[b * 2 + 1] + w2 * uv[c * 2 + 1]);
        const tx = Math.min(texture.w - 1, Math.max(0, Math.floor(u * texture.w))), ty = Math.min(texture.h - 1, Math.max(0, Math.floor(q * texture.h)));
        put(y * width + x, texture.data, (ty * texture.w + tx) * 4);
      }
    }
  }

  return function draw() {
    const image = new Float32Array(width * height * 3).fill(BACKGROUND), order = orders();
    for (const i of Array.from({ length: d.count }, (_, k) => k).sort((a, b) => order[a] - order[b])) {
      const opacity = d.opacities[i];
      if (opacity < 0.01) continue;
      const masks = Array.from(d.masks[i] || []).slice(0, d.maskCounts[i]).filter(m => m >= 0);
      const mask = masks.length ? new Float32Array(width * height) : null;
      for (const m of masks) raster(m, (p, data, z) => { mask[p] = Math.max(mask[p], data[z + 3] / 255); });
      const add = d.constantFlags[i] & 1, multiply = d.constantFlags[i] & 2;
      raster(i, (p, data, z) => {
        const alpha = data[z + 3] / 255 * opacity * (mask ? mask[p] : 1);
        if (alpha <= 0) return;
        for (let c = 0; c < 3; c++) {
          const s = data[z + c], o = image[p * 3 + c];
          image[p * 3 + c] = add ? Math.min(255, o + s * alpha) : multiply ? o * (1 - alpha + alpha * s / 255) : o * (1 - alpha) + s * alpha;
        }
      });
    }
    return { width, height, rgb: Uint8Array.from(image) };
  };
}

function chunk(type, body) {
  const out = Buffer.alloc(12 + body.length);
  out.writeUInt32BE(body.length, 0);
  out.write(type, 4, 'latin1');
  body.copy(out, 8);
  out.writeUInt32BE(zlib.crc32(out.subarray(4, 8 + body.length)), 8 + body.length);
  return out;
}
const words = (...values) => { const b = Buffer.alloc(values.length * 4); values.forEach((v, i) => b.writeUInt32BE(v, i * 4)); return b; };

/** 幾張同大小的畫面 → 無限循環的 APNG */
export function encodeApng(frames, fps) {
  const { width, height } = frames[0], header = Buffer.concat([words(width, height), Buffer.from([8, 2, 0, 0, 0])]);
  const out = [SIGNATURE, chunk('IHDR', header), chunk('acTL', words(frames.length, 0))];
  let sequence = 0;
  frames.forEach(({ rgb }, k) => {
    const timing = Buffer.alloc(6);
    timing.writeUInt16BE(1, 0); timing.writeUInt16BE(fps, 2);
    out.push(chunk('fcTL', Buffer.concat([words(sequence++, width, height, 0, 0), timing])));
    const rows = Buffer.alloc((width * 3 + 1) * height);
    for (let y = 0; y < height; y++) {          // 濾波 1（和左邊的差）：平塗的地方壓得比較小
      const to = y * (width * 3 + 1) + 1, from = y * width * 3;
      rows[to - 1] = 1;
      for (let x = 0; x < width * 3; x++) rows[to + x] = rgb[from + x] - (x >= 3 ? rgb[from + x - 3] : 0);
    }
    const data = zlib.deflateSync(rows);
    out.push(k === 0 ? chunk('IDAT', data) : chunk('fdAT', Buffer.concat([words(sequence++), data])));
  });
  return Buffer.concat([...out, chunk('IEND', Buffer.alloc(0))]);
}
