# 一次性設定 VPS 自動建站

適用於自管 Linux VPS，WordPress 5.9 以上的 HTTPS 多站台主站位於網域根目錄。每次操作會使用既有主站的 WordPress 與資料庫，新增子站和僅屬於該站的作者。建站不會複製主站文章或自動發布營運稿。WordPress 仍可能產生預設範例內容。

## 1. 確認環境

先解壓並切換到 serpwatch-site 目錄，使用 WordPress 檔案擁有者在 VPS 執行 `python3 preflight.py`。它列出偵測到的伺服器、相關程式和 PHP-FPM socket。沒有 config.json 時只做環境清點。

- Python 3.9 以上，PHP 7.4 以上，安裝 WP-CLI。使用既有 WordPress 站點的普通帳號執行，請勿使用 root 執行 WordPress。下文用 `wpdeploy` 示範，換成主機實際使用者。
- 確認 `wp --path=/var/www/wordpress core is-installed --network` 成功，主站已啟用應用程式密碼，可以建立子站。若還是單站，先備份資料庫和檔案，再依[官方多站台說明](https://developer.wordpress.org/advanced-administration/multisite/create-network/)評估轉換。工具不會替主站切換模式。
- 支援 Ubuntu 標準 Nginx + Certbot 或 Caddy 2。若同時有多個 Web 伺服器，請先確認負責公網 80、443 的實際服務。Apache、面板專用路徑、容器內的反向代理不適用下列範本。
- 使用 GoDaddy 新註冊、未使用的網域，或已啟用 Cloudflare 完整託管的網域。主機防火牆須允許公網 80、443。若設有 CAA，確認允許使用的發證機構。先用一個非主站的測試網域驗收。

## 2. 安裝固定命令

由 VPS 管理員先核對範本和路徑。以下是首次安裝示例，若已部署請先備份既有設定，勿以範本覆蓋正式檔。

```sh
sudo install -d -o root -g root -m 0755 /opt/serpwatch-site
sudo install -o root -g root -m 0644 host.py wordpress.php nginx_adapter.py preflight.py /opt/serpwatch-site/
sudo install -d -o wpdeploy -g wpdeploy -m 0755 /var/lib/serpwatch-sites
sudo install -o root -g root -m 0644 config.example.json /opt/serpwatch-site/config.json
sudoedit /opt/serpwatch-site/config.json
```

按實際主站設定 `network`（小寫 HTTPS 主站，不含尾斜線）、`public_ip`（VPS 公用 IPv4）、`wp_path`、`wp_cli` 和 `sites_dir`。範例的保留位址無法用於建站。所有路徑使用絕對路徑，勿將檔案放在網站公開目錄。保留 `server: auto` 會嘗試偵測正在運行的伺服器。多種服務並存時可明確指定 `nginx` 或 `caddy`。VPS 上無須放置任何 Cloudflare 權杖。

## 3. 僅設定使用中的 Web 伺服器

### Nginx

此版本使用 Ubuntu 標準套件路徑 /usr/sbin/nginx、/usr/bin/certbot。確認主 nginx.conf 在 http 區塊匯入 /etc/nginx/conf.d/*.conf。確認已有一個正式 Let's Encrypt 帳戶，且已依供應商流程完成註冊。若沒有帳戶，請管理員檢閱條款後自行完成。確認 Certbot 的續期排程已啟用。

1. 按主站實際設定修改 nginx.example.conf（根目錄、PHP-FPM socket、存取限制、固定網址、Authorization 標頭）。該片段只放 HTTPS server 區塊內的指令，不要放 server_name、listen 或另外的 server 區塊。若有外掛需要額外安全規則，應沿用主站的限制。
2. 設定 ACME 驗證目錄、片段及受限授權。僅授權下面的完整命令，請勿給 PHP、WP-CLI 或任意 Python 命令 sudo 權限。

```sh
sudo install -d -o root -g root -m 0755 /var/www/serpwatch-acme
sudo install -o root -g root -m 0644 nginx.example.conf /etc/nginx/snippets/serpwatch-multisite.conf
sudo nginx -t
sudo visudo -f /etc/sudoers.d/serpwatch-site
```

在 visudo 中填入以下一行。確認 /opt/serpwatch-site 及其上層目錄、程式、設定和 Nginx 片段歸 root 所有，其他帳號不可寫，使用一般檔案而非符號連結。

```
wpdeploy ALL=(root) NOPASSWD: NOSETENV: /usr/bin/python3 -I /opt/serpwatch-site/nginx_adapter.py
```

3. 每個網域建立專屬設定檔。執行時先以 HTTP webroot 驗證簽發憑證，再測試並重新載入 HTTPS。請在 Certbot 的續期 deploy hook 中安排 `/usr/sbin/nginx -t && /usr/sbin/nginx -s reload`，由管理員以 root 管理。首次成功後檢查續期排程與設定。遇到其他站點的同名、萬用或無法確認的動態規則會停止。
4. 另見 [Certbot webroot 與續期說明](https://eff-certbot.readthedocs.io/en/stable/using.html)。

### Caddy 2

在 config.json 指定 caddy 執行檔與 caddyfile 路徑。使用 Caddyfile.example 範例，依現有主站設定 PHP 與保護規則，在現有 Caddyfile 頂層加入 (sw-multisite) 和獨立的 `import /var/lib/serpwatch-sites/*.caddy`。勿直接覆蓋原檔。Caddy 需可讀取片段，部署帳號需能在本機 validate 和 reload，這代表可管理 Caddy 設定，只適用於可信任的管理環境。請勿將管理介面暴露至公網。請先用現有管理流程驗證並載入主設定。[Caddy 自動 HTTPS](https://caddyserver.com/docs/automatic-https)負責憑證簽發和續期。

## 4. 限制 SSH 並連接工作台

在 VPS 以 wpdeploy 執行 `/usr/bin/python3 -I /opt/serpwatch-site/preflight.py`。確認回覆包含 ok=true、正確的 network、server 及 ip。錯誤訊息會指出應核對的設定。此步驟不會修改 DNS 或建立站點。

為本機工作台使用獨立 SSH 金鑰。只把公鑰放入 VPS 上 wpdeploy 的 authorized_keys，使用以下限制，替換示例公鑰。私鑰留在本機，由本機 SSH agent 管理。

```
restrict,command="/usr/bin/python3 -I /opt/serpwatch-site/host.py" ssh-ed25519 請替換成實際公鑰 SerpWatch
```

在運行工作台的電腦編輯 ~/.ssh/config，主機名稱、帳號和金鑰路徑填實際值。另透過可信管道比對 VPS 的 SSH 主機指紋後加入 known_hosts。工作台只接受免互動、嚴格檢查指紋的連線。

```
Host sw-vps
    HostName vps.example
    User wpdeploy
    IdentityFile ~/.ssh/serpwatch_deploy
    IdentitiesOnly yes
```

在工作台「網域與收錄 → 一鍵建站」填寫主站網址、SSH 別名 sw-vps，選擇網域託管方式。已完成首次連線的客戶可展開「更新連線與 GoDaddy 設定」。

**已有 Cloudflare 完整託管**。使用只涵蓋待建站區域的 [Cloudflare 權杖](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/)，權限為 Zone Read 和 DNS Edit。區域狀態必須是 Active。

**GoDaddy 自動加入 Cloudflare 並更換 NS**。僅適用於可透過 GoDaddy 正式環境 API 管理的新網域。每個客戶設定一次即可。

1. 在 Cloudflare 複製帳戶 ID（Account ID）。[建立 API 權杖](https://developers.cloudflare.com/pulumi/tutorial/add-site/)，勾選 Zone → Zone → Edit 及 Zone → DNS → Edit，範圍為 Include → All zones from an account → 指定帳戶，以涵蓋新區域。建議使用獨立帳戶隔離權限。若帳戶沒有可見區域，另需 Account Settings → Read 供首次驗證。
2. 在 [GoDaddy 開發者後台](https://developer.godaddy.com/en/personal-access-token)建立正式環境 PAT，只選 `domains.domain:read` 與 `domains.nameserver:update`。將 PAT 填入工作台，Secret 留空。若已有舊版正式 Key，才使用 Key 與 Secret 組合。參閱 [GoDaddy 資格與權杖](https://developer.godaddy.com/en/docs/api-users/auth)及 [NS 權限說明](https://developer.godaddy.com/en/docs/api-users/domains/manage/dns)。註冊商保護或個別後綴限制可能需要另行處理。
3. 按「驗證並儲存連線」。只檢查主機與讀取權，實際寫入權限在提交建站後核對。授權以本機權限 0600 保存於 publishing-private，不另行加密。切勿貼在聊天、寫進 VPS 設定、使用全域金鑰或將工作台暴露於公網。移除建站授權不會撤銷平台端權杖或移除既有發文帳號與站點。

## 5. 批次建站和故障處理

每行一個根網域，可加「| 站名」。每批最多 20 個網域。選擇「自動加入 Cloudflare 並更換 GoDaddy NS」才會委派新網域。切換 NS 會影響整個網域，只能對有管理權、未使用的網域操作。若未勾選且在新增 DNS 時失敗，可從原任務選擇「改用 GoDaddy 自動託管」另行授權。

工作台只從 GoDaddy 預設停放狀態切換。遇到自訂 NS、網站、郵件、未知紀錄、DNSSEC 或無法確認父區 DS 時會停止。切換前只在待啟用區域設定 DNS-only 根網域 A，並保留 GoDaddy [預設 DMARC](https://www.godaddy.com/help/what-is-dkim-dmarc-and-spf-24605)。不複製停放頁、www 或 Domain Connect，不主動關閉 DNSSEC。已委派到正確 Cloudflare NS 的網域不重複切換。現有啟用區域若已有同一個 IP 的 DNS-only A 則沿用，不同 IP、代理模式、AAAA 或 CNAME 衝突會停止。

NS 每 5 分鐘複查一次，最長 48 小時。需要 GoDaddy 記錄、Cloudflare 啟用狀態與公開 NS 同時符合才會繼續。公開 DS 和 NS 透過 Google Public DNS 查詢，結果可能受快取影響，僅提供網域名稱。可展開「查看 NS」比對原值與目標。若送出結果不確定，重試只會核對，不會再次提交 NS。請在 GoDaddy 檢查實際委派狀態。停止任務無法撤銷已提交的變更。

工作台需要保持執行。DNS 或 TLS 等待期間每分鐘左右重新檢查，超過一小時改為需處理。每站分開核對，成功後可按「撰寫文章」。失敗時先查看 Cloudflare、伺服器和憑證實際狀態，保留原任務重試。工具不會刪除 DNS、撤銷憑證或移除已建立的子站。重試可能輪替該任務專用的作者應用程式密碼。請保留本機資料庫和授權目錄，勿將任務標記或作者密碼傳給他人。
