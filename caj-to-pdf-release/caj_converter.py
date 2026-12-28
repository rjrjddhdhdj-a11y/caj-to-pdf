"""Run with python caj_converter.py to open the local converter."""

import hashlib
import io
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote
from urllib.request import urlopen
import webbrowser
import zipfile


VERSION = "0.8.1"
PACKAGE = f"caj2pdf-v{VERSION}-x86_64-pc-windows-msvc.zip"
RELEASE = f"https://github.com/rwv/caj2pdf-rust/releases/download/v{VERSION}/{PACKAGE}"
PACKAGE_SHA256 = "28e33cdbf637a3177f7c96a9408d9512d1f6b13a94fed7204c83e6464a515eb6"
MAX_BYTES = 128 * 1024 * 1024
TOKEN = secrets.token_urlsafe(24)
ENGINE_LOCK = threading.Lock()


def install_engine(package):
    if hashlib.sha256(package).hexdigest() != PACKAGE_SHA256:
        raise ValueError("转换引擎校验失败，请重试。")
    folder = Path(tempfile.gettempdir()) / f"local-caj-converter-{VERSION}"
    folder.mkdir(exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as staging:
            temporary = Path(staging.name)
            try:
                staging.write(archive.read("caj2pdf.exe"))
                staging.close()
                temporary.replace(folder / "caj2pdf.exe")
            finally:
                staging.close()
                temporary.unlink(missing_ok=True)
    return folder / "caj2pdf.exe"


def get_engine():
    existing = shutil.which("caj2pdf")
    if existing:
        return Path(existing)
    if os.name != "nt" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise ValueError("请安装适用于本机的 caj2pdf-rust，并将 caj2pdf 加入 PATH。")
    with ENGINE_LOCK:
        cached = Path(tempfile.gettempdir()) / f"local-caj-converter-{VERSION}" / "caj2pdf.exe"
        if cached.is_file():
            return cached
        with urlopen(RELEASE, timeout=60) as response:
            package = response.read(40 * 1024 * 1024)
        return install_engine(package)


PAGE = r"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CAJ 转 PDF</title>
<style>
*{box-sizing:border-box} body{margin:0;background:#f4f7fb;color:#152842;font:16px Inter,"Microsoft YaHei",system-ui,sans-serif}
header{background:#142640;color:white;padding:17px max(20px,calc((100vw - 880px)/2));white-space:nowrap;font-weight:700}
main{max-width:920px;margin:auto;padding:44px 20px} h1{font-size:clamp(2rem,6vw,3.1rem);margin:0 0 12px}
p{line-height:1.6;color:#455b74} .drop{text-align:center;border:2px dashed #a7bad3;border-radius:16px;background:#fff;padding:30px 14px;margin-top:24px}
.drop.active{background:#e7f0ff;border-color:#215bbc}.toolbar{margin:18px 0;display:flex;align-items:center;gap:14px}
button,a{font:inherit;padding:8px 13px;border:1px solid #b5c6dc;border-radius:7px;background:white;color:#194c93;cursor:pointer;text-decoration:none}
button.primary{background:#235cbc;color:white;border-color:#235cbc}button:disabled{opacity:.5;cursor:default}
:focus-visible{outline:3px solid #74a6fc;outline-offset:3px}.row{display:flex;gap:12px;flex-wrap:wrap;align-items:center;background:white;border:1px solid #dce5f0;border-radius:9px;margin:8px 0;padding:12px}
.file{flex:1 1 200px;overflow-wrap:anywhere}.file small{display:block;margin-top:4px;color:#455b74}.file small.error{color:#9c2929}
</style>
<header>文件转换工具</header>
<main>
  <h1>CAJ 转 PDF</h1>
  <p>在本机批量转换文献，完成后可预览或下载 PDF。</p>
  <section class="drop" id="drop">
    <button id="pick" class="primary">选择文件</button>
    <input type="file" id="files" accept=".caj,.nh,.kdh" multiple hidden>
    <p>也可拖入 CAJ、NH、KDH 文件。单个文件最多 128 MB。</p>
  </section>
  <div class="toolbar">
    <button id="start" class="primary" disabled>开始转换</button>
    <button id="downloadAll" disabled>批量下载 ZIP</button>
    <span id="summary" role="status">等待添加文件</span>
  </div>
  <section id="queue" aria-label="转换队列"></section>
  <p>Windows x64 首次转换时会自动下载引擎，约 33 MB。</p>
</main>
<script>
const get = id => document.getElementById(id);
const input = get('files'), drop = get('drop'), start = get('start'), downloadAll = get('downloadAll');
const jobs = [];
let running = false;

// 以下为纯前端 ZIP 打包（store 不压缩），无需任何第三方库
const crcTable = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();
function crc32(bytes) {
  let c = 0xFFFFFFFF;
  for (let i = 0; i < bytes.length; i++) c = crcTable[(c ^ bytes[i]) & 0xFF] ^ (c >>> 8);
  return (c ^ 0xFFFFFFFF) >>> 0;
}
function dosDateTime(d) {
  const time = ((d.getHours() & 31) << 11) | ((d.getMinutes() & 63) << 5) | ((d.getSeconds() / 2) & 31);
  const date = (((d.getFullYear() - 1980) & 127) << 9) | (((d.getMonth() + 1) & 15) << 5) | (d.getDate() & 31);
  return {time, date};
}
function pdfName(name) {
  return name.replace(/\.[^.]+$/, '') + '.pdf';
}
function downloadBlob(blob, name) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function buildZip(entries) {
  const enc = new TextEncoder();
  const {time, date} = dosDateTime(new Date());
  const localParts = [], centralParts = [];
  let offset = 0;
  const used = new Set();
  for (const entry of entries) {
    let name = entry.name;
    const dot = name.lastIndexOf('.');
    const base = dot > 0 ? name.slice(0, dot) : name;
    const ext = dot > 0 ? name.slice(dot) : '';
    let i = 1;
    while (used.has(name)) name = base + ' (' + (i++) + ')' + ext;
    used.add(name);
    const nameBytes = enc.encode(name);
    const data = new Uint8Array(await entry.blob.arrayBuffer());
    const crc = crc32(data);
    const size = data.length;
    const lh = new DataView(new ArrayBuffer(30));
    lh.setUint32(0, 0x04034b50, true);   // 本地文件头签名
    lh.setUint16(4, 20, true);           // 解压所需版本
    lh.setUint16(6, 0x0800, true);       // UTF-8 文件名标志
    lh.setUint16(8, 0, true);            // 0 = 不压缩
    lh.setUint16(10, time, true);
    lh.setUint16(12, date, true);
    lh.setUint32(14, crc, true);
    lh.setUint32(18, size, true);
    lh.setUint32(22, size, true);
    lh.setUint16(26, nameBytes.length, true);
    lh.setUint16(28, 0, true);
    localParts.push(new Uint8Array(lh.buffer), nameBytes, data);
    const ch = new DataView(new ArrayBuffer(46));
    ch.setUint32(0, 0x02014b50, true);   // 中央目录签名
    ch.setUint16(4, 20, true);
    ch.setUint16(6, 20, true);
    ch.setUint16(8, 0x0800, true);
    ch.setUint16(10, 0, true);
    ch.setUint16(12, time, true);
    ch.setUint16(14, date, true);
    ch.setUint32(16, crc, true);
    ch.setUint32(20, size, true);
    ch.setUint32(24, size, true);
    ch.setUint16(28, nameBytes.length, true);
    ch.setUint16(30, 0, true);
    ch.setUint16(32, 0, true);
    ch.setUint16(34, 0, true);
    ch.setUint16(36, 0, true);
    ch.setUint32(38, 0, true);
    ch.setUint32(42, offset, true);
    centralParts.push(new Uint8Array(ch.buffer), nameBytes);
    offset += 30 + nameBytes.length + size;
  }
  const cdSize = centralParts.reduce((n, p) => n + p.length, 0);
  const eocd = new DataView(new ArrayBuffer(22));
  eocd.setUint32(0, 0x06054b50, true);  // 结束记录签名
  eocd.setUint16(8, entries.length, true);
  eocd.setUint16(10, entries.length, true);
  eocd.setUint32(12, cdSize, true);
  eocd.setUint32(16, offset, true);
  return new Blob([...localParts, ...centralParts, new Uint8Array(eocd.buffer)], {type: 'application/zip'});
}
function add(files) {
  for (const file of files) {
    const row = document.createElement('div');
    row.className = 'row';
    const label = document.createElement('div');
    label.className = 'file';
    const title = document.createElement('strong');
    title.textContent = file.name;
    const status = document.createElement('small');
    status.textContent = '待转换';
    label.append(title, status);
    row.append(label);
    get('queue').append(row);
    jobs.push({file, row, status, done: false});
  }
  update();
}
function update() {
  const complete = jobs.filter(job => job.done).length;
  start.disabled = running || complete === jobs.length;
  downloadAll.disabled = running || complete === 0;
  get('summary').textContent = jobs.length ? '已完成 ' + complete + ' / ' + jobs.length : '等待添加文件';
}
function action(label, url) {
  const link = document.createElement('a');
  link.href = url;
  link.textContent = label;
  return link;
}
get('pick').onclick = () => input.click();
input.onchange = () => { add(input.files); input.value = ''; };
drop.ondragover = event => { event.preventDefault(); drop.classList.add('active'); };
drop.ondragleave = () => drop.classList.remove('active');
drop.ondrop = event => {
  event.preventDefault();
  drop.classList.remove('active');
  add(event.dataTransfer.files);
};
start.onclick = async () => {
  running = true;
  update();
  for (const job of jobs.filter(item => !item.done)) {
    job.status.className = '';
    job.status.textContent = '正在转换…';
    try {
      if (job.file.size > __MAX__) throw new Error('文件超过 128 MB');
      const response = await fetch('/convert', {
        method: 'POST',
        headers: {'X-Local-Token': '__TOKEN__', 'X-Filename': encodeURIComponent(job.file.name)},
        body: job.file
      });
      if (!response.ok) throw new Error((await response.json()).error);
      const blob = await response.blob();
      job.blob = blob;
      const url = URL.createObjectURL(blob);
      const preview = action('预览', url);
      preview.target = '_blank';
      preview.rel = 'noopener';
      const download = action('下载', url);
      download.download = job.file.name.replace(/\.[^.]+$/, '.pdf');
      job.row.append(preview, download);
      job.done = true;
      job.status.textContent = '已转换';
    } catch (error) {
      job.status.className = 'error';
      job.status.textContent = error.message;
    }
    update();
  }
  running = false;
  update();
};
downloadAll.onclick = async () => {
  const done = jobs.filter(job => job.done && job.blob);
  if (!done.length) return;
  if (done.length === 1) {
    downloadBlob(done[0].blob, pdfName(done[0].file.name));
    return;
  }
  downloadAll.disabled = true;
  const oldText = downloadAll.textContent;
  downloadAll.textContent = '打包中…';
  await new Promise(resolve => setTimeout(resolve, 50));
  try {
    const entries = done.map(job => ({name: pdfName(job.file.name), blob: job.blob}));
    const zip = await buildZip(entries);
    const stamp = new Date().toISOString().slice(0, 10);
    downloadBlob(zip, 'CAJ转换结果_' + stamp + '.zip');
  } catch (error) {
    alert('打包失败：' + error.message);
  } finally {
    downloadAll.textContent = oldText;
    update();
  }
};
</script>
</html>""".replace("__TOKEN__", TOKEN).replace("__MAX__", str(MAX_BYTES))


class ConverterHandler(BaseHTTPRequestHandler):
    def send_headers(self, status, content_type, size):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

    def error(self, status, message):
        body = json.dumps({"error": message}, ensure_ascii=False).encode()
        self.send_headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def valid_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if not self.valid_host() or self.path != "/":
            self.send_error(404)
            return
        body = PAGE.encode()
        self.send_headers(200, "text/html; charset=utf-8", len(body))
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/convert" or not self.valid_host():
            self.error(404, "未知请求")
            return
        if not secrets.compare_digest(self.headers.get("X-Local-Token", ""), TOKEN):
            self.error(403, "请从本地转换页面提交文件。")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        suffix = Path(unquote(self.headers.get("X-Filename", ""))).suffix.lower()
        if suffix not in {".caj", ".nh", ".kdh"} or not 0 < size <= MAX_BYTES:
            self.error(400, "请选择大小在 128 MB 以内的 CAJ、NH 或 KDH 文件。")
            return
        self.connection.settimeout(60)
        with tempfile.TemporaryDirectory(prefix="caj-convert-") as folder:
            source = Path(folder) / ("input" + suffix)
            output = Path(folder) / "result.pdf"
            try:
                with source.open("wb") as stream:
                    remaining = size
                    while remaining:
                        chunk = self.rfile.read(min(remaining, 1024 * 1024))
                        if not chunk:
                            raise ValueError("文件未完整接收，请重新选择。")
                        stream.write(chunk)
                        remaining -= len(chunk)
                engine = get_engine()
                result = subprocess.run(
                    [str(engine), str(source), "-o", str(output)],
                    capture_output=True, timeout=180,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if result.returncode or not output.is_file():
                    detail = result.stderr.decode("utf-8", errors="replace").strip()[:400]
                    self.error(422, "该文件转换失败。" + detail)
                    return
                with output.open("rb") as pdf:
                    if pdf.read(5) != b"%PDF-":
                        self.error(422, "转换结果缺少 PDF 文件头。")
                        return
                    pdf.seek(0)
                    self.send_headers(200, "application/pdf", output.stat().st_size)
                    shutil.copyfileobj(pdf, self.wfile)
            except (BrokenPipeError, ConnectionResetError):
                return
            except subprocess.TimeoutExpired:
                self.error(504, "转换超过 3 分钟，请重试。")
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                self.error(500, f"处理失败（{exc}）")


def main():
    with ThreadingHTTPServer(("127.0.0.1", 0), ConverterHandler) as server:
        address = f"http://127.0.0.1:{server.server_port}/"
        print(f"CAJ 转 PDF 已启动\n{address}\n按 Ctrl+C 退出", flush=True)
        webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
