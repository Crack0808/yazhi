"""一鍵建站的連線表單、工作清單與靜態部署包。"""
from html import escape as e
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode
from zipfile import ZipFile, ZIP_DEFLATED

from .domain_watch import stamp
from .provision import LIMIT, ACTIVE, STEPS
from .ui import icon
from .web_domains import link, form, badge

LABELS = {"queued":("排隊中",""),"running":("執行中","working"),"waiting":("等待生效","waiting"),
          "stopped":("已停止",""),"failed":("需處理","rejected"),"done":("已完成","closed")}


def kit():
    # 固定清單避免將實際的 config.json、授權或開發時的檔案加入下載。
    root = Path(__file__).resolve().parents[1] / "deploy" / "serpwatch-site"
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as archive:
        for name in ("README.md","config.example.json","host.py","wordpress.php","nginx_adapter.py",
                     "nginx.example.conf","Caddyfile.example","preflight.py"):
            archive.write(root / name, "serpwatch-site/" + name)
    return data.getvalue()


def _delegation(job):
    if not job["delegation"]:
        return ""
    if not job["target_ns"]:
        return '<p class="tiny">GoDaddy 自動託管</p>'
    original, target = job["original_ns"], job["target_ns"]
    previous = f'<p class="tiny">原 NS · {e(original)}</p>' if original != target else ""
    return (f'<details class="ns-summary" data-job="{job["id"]}"><summary>GoDaddy · 查看 NS</summary>'
            f'{previous}<p class="tiny">Cloudflare · {e(target)}</p></details>')


def progress(app, cid):
    jobs = app.provision.jobs(cid)
    cfg = app.provision.config(cid)
    active = sum(j["state"] in ACTIVE for j in jobs)
    ready = sum(j["state"]=="done" and bool(j["connected"]) for j in jobs)
    enabled = app.provision.enrolled(cfg)
    rows = []
    for job in jobs:
        state = job["state"]
        label = LABELS[state]
        action = ""
        start = form(app,cid,"build",revision=cfg.get("profile",""),job=job["id"])
        if state == "done" and job["connected"]:
            href = link(cid,"articles",new=1,site_id=job["site_id"])
            action = f'<a href="{href}" class="btn">{icon("edit",15)}撰寫文章</a>'
        elif state in ("failed","stopped","done") and cfg:
            if state=="done":
                label = ("已解除連結","")
            text = "重新綁定" if state=="done" else "重試"
            note = "本任務包含加入 Cloudflare 與更換 GoDaddy NS。" if job["delegation"] else ""
            action = (start + f'<button name="action" value="vps_retry" data-confirm="{note}確認由原任務繼續設定 {e(job["domain"])}？">'
                      f'{icon("refresh",15)}{text}</button></form>')
            if enabled and state == "failed" and job["step"] == "dns" and not job["site_id"] and not job["delegation"]:
                action += (form(app,cid,"build",revision=cfg["profile"],job=job["id"],action="vps_retry_ns")
                           + '<button class="quiet" name="auto_ns" value="1" '
                           f'data-confirm="確認 {e(job["domain"])} 是已註冊且未使用的新網域，並授權加入 Cloudflare、在 GoDaddy 更換全網域 NS 後建站？">'
                           '改用 GoDaddy 自動託管</button></form>')
        elif state in ("queued","waiting"):
            action = start + '<button name="action" value="vps_stop" class="quiet">停止後續步驟</button></form>'
        rows.append(
            f'<tr><td><strong>{e(job["domain"])}</strong><p class="tiny">{e(job["title"])}</p>{_delegation(job)}</td>'
            f'<td>{badge(label)}</td><td>{STEPS[job["step"]]}<p class="tiny">{e(job["detail"])}</p></td>'
            f'<td class="num">{stamp(job["updated"])}</td><td>{action}</td></tr>')
    if rows:
        table = ('<div class="table-wrap"><table><thead><tr><th>網域 / 站名</th><th>狀態</th><th>目前步驟</th>'
                 f'<th>更新時間</th><th>操作</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')
    else:
        table = ('<div class="blank">' + icon("globe",27) + '<h3>尚無建站任務</h3>'
                 '<p>完成連線後，貼上已註冊的網域即可建站。成功的網站會加入此客戶的發布清單。</p></div>')
    return (f'<section class="card" id="build-jobs" data-active="{active}" '
            f'data-url="/domains/builds?{e(urlencode({"client":cid}))}">'
            f'<div class="dhead"><h2>建站進度 <small>{active} 個進行中 · {ready} 個已連結</small></h2>'
            f'<a href="{link(cid,"sites")}">管理 WordPress 網站 {icon("chevron",15)}</a></div>'
            f'{table}<p class="footnote">停止或失敗時會保留已完成的步驟。請核對提示後從原任務重試，系統會檢查現有紀錄。</p></section>')


def _registrar(enabled, values):
    selected = values.get("enroll", "godaddy" if enabled else "existing") == "godaddy"
    hint = "留空沿用已驗證的帳戶" if enabled else "32 位帳戶 ID，請勿填區域 ID"
    key_hint = "留空沿用已儲存的授權" if enabled else "正式環境 Personal Access Token"
    label = "保留現有 NS，移除本機 GoDaddy 授權" if enabled else "已在 Cloudflare 啟用，保留現有 NS"
    return (
        '<label>網域託管方式<select name="enroll">'
        f'<option value="existing">{label}</option>'
        f'<option value="godaddy"{" selected" if selected else ""}>GoDaddy 自動加入 Cloudflare 並更換 NS</option>'
        '</select></label>'
        '<div class="registrar-settings">'
        f'<label>Cloudflare 帳戶 ID<input name="cf_account" maxlength="32" autocomplete="off" placeholder="{hint}"></label>'
        '<p class="tiny">選擇此帳戶下的所有區域，開放 Zone 編輯與 DNS 編輯。帳戶尚無可見區域時也需帳戶設定讀取權。'
        ' <a href="https://dash.cloudflare.com/profile/api-tokens" target="_blank" rel="noreferrer">建立權杖 ↗</a></p>'
        '<label>GoDaddy 個人存取權杖（PAT）<input name="gd_key" type="password" '
        f'autocomplete="new-password" placeholder="{key_hint}"></label>'
        '<p class="tiny"><a href="https://developer.godaddy.com/en/personal-access-token" target="_blank" '
        'rel="noreferrer">建立 GoDaddy 權杖 ↗</a> 勾選 <code>domains.domain:read</code> 與 '
        '<code>domains.nameserver:update</code>。不需要購買權限。</p>'
        '<details><summary>使用舊版 GoDaddy API Key</summary><label>上方改填正式環境 Key，這裡填 Secret'
        '<input type="password" name="gd_secret" autocomplete="new-password" placeholder="使用 PAT 時請留空"></label></details>'
        '</div>')


def view(app, cid, q, values):
    cfg = app.provision.config(cid)
    enabled = app.provision.enrolled(cfg)
    revision = cfg.get("profile","")
    alias = e(values.get("alias",cfg.get("alias","")))
    network = values.get("network",cfg.get("network",""))
    if any(c in network for c in ("@","?","#")):
        network = ""
    domain = q.get("domain","")
    batch = values.get("batch",domain if any(r["domain"]==domain for r in app.content.watch.rows(cid)) else "")
    checked = values.get("owned")=="1"
    panel = (form(app,cid,"build",action="vps_save",revision=revision,domain=domain) +
             '<label>WordPress 多站台主站<input required type="url" name="network" '
             f'placeholder="https://my-site.com" value="{e(network)}"></label>'
             f'<label>本機 SSH 別名<input required name="alias" value="{alias}" placeholder="例如 sw-vps" maxlength="100"></label>'
             f'{_registrar(enabled, values)}'
             '<label>Cloudflare API 權杖<input required type="password" name="cf_token" autocomplete="new-password" '
             'placeholder="請填寫 API Token"></label>'
             '<p class="tiny">連線僅檢查讀取權與主機環境，不修改任何網域。權杖存放在本機私人目錄，請勿分享。</p>'
             f'<button class="primary">{icon("link",16)}驗證並儲存連線</button></form>')
    kit_link = ('<a class="btn" href="/domains/serpwatch-site.zip" download="serpwatch-site.zip">'
                f'{icon("file",16)}下載 VPS 部署包</a>')
    instructions = ('<ol class="build-guide"><li>將工具放到 VPS，依包內 README 安裝。可先執行 '
                    '<code>python3 preflight.py</code> 檢查伺服器類型。</li>'
                    '<li>使用受限 SSH 金鑰連線。支援 Nginx 搭配 Certbot，或 Caddy。主站須已開啟 WordPress 多站台。</li>'
                    '<li>已啟用的區域只需 Zone 讀取與 DNS 編輯。新註冊的 GoDaddy 網域可在下方選擇自動託管，依提示設定權限。</li></ol>')
    if cfg:
        website = e(cfg["network"])
        panel = (f'<div class="dhead"><h2>主機連線</h2>{badge(("已驗證","closed"))}</div>'
                 f'<strong class="connected-url">{website}</strong><p class="tiny">WordPress 多站台 · {e(cfg["server"])} · {e(cfg["ip"])}</p>'
                 f'<p class="tiny">SSH {e(cfg["alias"])} · 最近驗證 {stamp(cfg["updated"])}</p>'
                 f'<p class="tiny">{"GoDaddy 已連線，可自動加入 Cloudflare 並更換 NS。" if enabled else "目前只處理已啟用的 Cloudflare 網域。"}</p>'
                 f'<details class="build-config"{" open" if values.get("action")=="vps_save" else ""}><summary>更新連線與 GoDaddy 設定</summary>'
                 f'{kit_link}{instructions}{panel}{form(app,cid,"build",revision=revision)}'
                 '<button name="action" class="quiet" value="vps_remove" data-confirm="只移除本機建站授權，保留網站、DNS 與已連結的發文帳號？">移除建站授權</button></form></details>')
    else:
        panel = (f'<div class="dhead"><h2>首次連線</h2>{kit_link}</div>'
                 f'<details class="build-config"><summary>如何設定 VPS 和 Cloudflare？</summary>{instructions}</details>{panel}')
    setup = f'<section class="card">{panel}</section>'
    if enabled:
        consent = ' checked' if values.get("action") == "vps_start" and values.get("auto_ns") == "1" else ''
        choice = (f'<div class="ns-choice"><label><input type="checkbox" name="auto_ns" value="1"{consent}> '
                  '自動加入 Cloudflare 並更換 GoDaddy NS</label>'
                  '<p class="tiny">這批都是尚未使用的新網域時才勾選。切換 NS 會影響整個網域。遇到郵件、'
                  '自訂紀錄或 DNSSEC 會停止切換。未勾選時只處理已在 Cloudflare 啟用的網域。</p></div>')
    else:
        choice = ('<p class="tiny">要處理剛在 GoDaddy 註冊的新網域，請在連線設定中將「網域託管方式」選為 '
                  '「GoDaddy 自動加入 Cloudflare 並更換 NS」。已託管的網域可直接建站。</p>')
    plan = (
        f'<section class="card build-batch"><h2>{icon("globe",18)}批次建立子站</h2>'
        f'{form(app,cid,"build",action="vps_start",revision=revision)}'
        f'<label>已註冊的網域 <small>每行一個，最多 {LIMIT} 個</small>'
        f'<textarea required rows="5" maxlength="8000" name="batch" {"readonly" if not cfg else ""} '
        f'placeholder="example.com | 網站名稱&#10;example.tw">{e(batch)}</textarea></label>'
        f'<p class="tiny">可在網域後加「| 站名」。每站新增根網域 A 紀錄，不開啟代理。切換時保留 GoDaddy 預設 DMARC 防護。</p>{choice}'
        '<div class="build-flow">檢查權限 → <span data-ns-step hidden>加入 Cloudflare → 更新 NS → </span>DNS 解析 → SSL 憑證 → 建立子站 → 綁定帳號</div>'
        '<label><input type="checkbox" name="owned" value="1" required'
        f'{" checked" if checked else ""}{" disabled" if not cfg else ""}> 我有權管理這些網域，確認可將它們指向此主機。</label>'
        f'<div class="dactions"><button class="primary" {"disabled" if not cfg else ""} '
        f'data-setup-ip="{e(cfg.get("ip",""))}">{icon("play",16)}一鍵建立並綁定</button></div>'
        + ('' if cfg else '<p class="tiny">完成首次連線後即可建站。</p>') + '</form></section>')
    return (f'<div class="dgrid sites build">{setup}{plan}</div>' + progress(app,cid))
