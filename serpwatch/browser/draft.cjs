'use strict';

const platforms = require('./platforms.json');
const escape = text => String(text || '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[c]);

// Same isolated profile, fresh about:blank tab. No network requests or storage.
// A share intent containing the text is constructed only after a user clicks.
function draftHtml(job) {
  const site = platforms[job.platform];
  const share = site.intent && !job.update
    ? '<button id="intent" class="primary">帶入 ' + escape(site.name) + ' 編輯器</button>' +
      '<small>點擊才會將全文放入官方分享網址，可能保留在瀏覽紀錄。請勿帶入私密內容。</small>'
    : '';
  const hint = job.update ? '請在另一個分頁更新原頁面，完成後到工作台核對原網址。' : site.hint;
  return '<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="referrer" content="no-referrer">' +
    '<meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'">' +
    '<title>稿件 · ' + escape(site.name) + '</title><style>' +
    '*{box-sizing:border-box}body{margin:0;background:#f5f7fb;color:#17223a;font:15px/1.65 system-ui,sans-serif}' +
    'main{margin:5vh auto;max-width:770px;padding:0 22px}strong{color:#315fdf}h1{font-size:23px;margin:8px 0;overflow-wrap:anywhere}' +
    'section{background:white;border:1px solid #dce2ed;border-radius:16px;padding:22px;margin:18px 0}' +
    'header,footer{display:flex;align-items:center;gap:10px;flex-wrap:wrap}header{justify-content:space-between}' +
    'textarea{background:#f7f9fc;width:100%;font:inherit;color:inherit;padding:12px;border:1px solid #dce2ed;border-radius:9px;margin:10px 0;resize:vertical}' +
    'small,output{display:block;color:#536584}button{font:inherit;font-weight:600;cursor:pointer;padding:6px 12px;border-radius:8px;' +
    'border:1px solid #dce2ed;color:#315fdf;background:white}button.primary{background:#315fdf;color:white;border-color:#315fdf}</style>' +
    '<main><strong>SerpWatch　/　稿件</strong><h1>' + escape(site.name) + ' · ' + escape(job.alias) + '</h1>' +
    '<small>' + escape(job.identity || '已手動確認。請核對另一分頁的實際登入帳號。') + '</small><p>' + escape(hint) + '</p>' +
    '<section><header><label for="title">標題</label><button data-copy="title">複製標題</button></header>' +
    '<textarea readonly id="title" rows="2">' + escape(job.headline) + '</textarea>' +
    '<header><label for="content">正文</label><button data-copy="content">複製正文</button></header>' +
    '<textarea readonly id="content" rows="8">' + escape(job.content) + '</textarea>' +
    '<footer><button data-copy="all">複製全文</button>' + share + '<output aria-live="polite"></output></footer></section>' +
    '<p>在原站完成操作後，複製公開網址，回到工作台確認上線。請於 7 分鐘內完成，避免視窗關閉。</p>' +
    '<script>const titleText=document.getElementById("title").value, bodyText=document.getElementById("content").value;' +
    'const full=titleText+"\\n\\n"+bodyText, statusEl=document.querySelector("output");' +
    'document.querySelectorAll("[data-copy]").forEach(b=>b.onclick=()=>{const key=b.dataset.copy;' +
    'const area=key==="all"?document.createElement("textarea"):document.getElementById(key);' +
    'if(key==="all"){area.value=full;document.querySelector("section").append(area)}area.select();' +
    'let copied=false;try{copied=document.execCommand("copy")}catch{}statusEl.textContent=copied?"已複製":"請按 ⌘C 或 Ctrl+C 複製選取的內容";' +
    'if(key==="all"&&copied)area.remove()});' +
    (share ? 'document.getElementById("intent").onclick=()=>{const url=' + JSON.stringify(site.intent) +
      '+encodeURIComponent(full);if(url.length>7500){statusEl.textContent="內容過長，請改用複製全文。";return}location.assign(url)};' : '') +
    '</script></main></html>';
}

async function openDraft(ctx, source, job) {
  const draft = await ctx.newPage();
  if (draft.url() !== 'about:blank') throw new Error('Expected an empty draft tab');
  await draft.setContent(draftHtml(job), {waitUntil:'domcontentloaded'});
  if (job.platform !== 'x' && job.platform !== 'threads') await source.bringToFront();
}

module.exports = {draftHtml, openDraft};
