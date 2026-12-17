"""按主題輪換自助建站的公開說明與產品查詢。只傳預設關鍵詞，不包含客戶資料。"""

ROUND_OPTIONS = (1, 3, 5)
MIXED = "mixed"
TAGS = "tags"
CATALOG = "catalog"
AUTHORS = "authors"
SITEWIDE = "sitewide"

# 每個主題都有不同角度。下一批沿用上批進度，跨主題時每五輪各用一組。
_QUERIES = {
    "profile": ("個人介紹頁", (
        "Create your free link in bio page share your links anywhere yourname sign up",
        "personal page create a public profile page with a custom URL your username get started free",
        "免費個人簡介頁 建立個人連結頁 自訂網址 公開分享 註冊",
        "build your own personal homepage online share your bio yourname start for free",
        "create a public creator page link in bio customize your username and publish get started",
        "free digital business card public profile page share your own unique link example",
    )),
    "en": ("英文建站平台", (
        "free website builder publish your website on a free subdomain yoursite get started",
        "create a landing page publish for free hosted subdomain example website builder",
        "how do I publish my website free website address subdomain example help center",
        "launch a free one page website with your own URL free hosting start building",
        "publish a public site drag and drop website builder included subdomain create a free website",
        "free static website hosting publish your own site project subdomain example documentation",
    )),
    "article": ("部落格與文章", (
        "start a free blog publish posts on your own subdomain yourname sign up writing platform",
        "部落格 寫作平台 官方教學 建立自己的部落格 公開發布原創文章",
        "publish a newsletter on your own website free subdomain start writing get started",
        "create a public publication website for your articles custom URL blogging platform help center",
        "免費網誌平台 申請部落格 自訂網址 發佈公開文章 教學",
        "developer blogging platform create your blog for free publish articles hosted subdomain example",
    )),
    "portfolio": ("作品集與文件", (
        "create your free online portfolio website publish your work yourname portfolio URL get started",
        "publish public documentation site free hosted subdomain project name docs getting started",
        "設計師 免費建立作品集網站 個人網址 公開發布 官方教學",
        "free photography portfolio website builder publish on a free subdomain sign up",
        "create a public knowledge base site publish your docs on a free subdomain example",
        "create your public design portfolio profile share a custom URL username sign up free",
    )),
    "zh": ("中文建站平台", (
        "免費自助架站平台 建立自己的網站 發布網站 免費子網域 網址範例 立即開始",
        "一頁式網站 建立個人網站 免費網址 公開上線 操作教學",
        "自助建站 免费创建个人主页 发布网站 免费二级域名 网站模板",
        "架設品牌官網 自訂子網域 免費方案 發布網頁 開始建站",
        "免費網站製作工具 拖曳式架站 建立網站 公開分享 取得專屬網址",
        "線上製作個人網站 選擇範本 網站發布 網域設定 說明中心",
    )),
}

_ROTATION = {k: queries for k, (_, queries) in _QUERIES.items()}
_ROTATION[MIXED] = tuple(query for group in zip(*_ROTATION.values()) for query in group)
# 標籤說明與建站查詢各自輪換，只搜尋作者使用文件。
_ROTATION[TAGS] = (
    "Help center adding relevant tags to your posts how readers find public posts by tag",
    "How do I use hashtags on my posts tap a hashtag see public posts official help center",
    "Help center add tags to your photos click on a tag to see other public photos tagging guidelines",
    "Help center writers add tags to your story readers can find stories with the same tag",
    "官方說明中心 如何在自己的貼文加入主題標籤 點選標籤 查看其他公開貼文",
    "Creator help how to categorize your published articles with tags browse all posts in a tag",
    "How do I tag my artwork find other works with the same tag help center tagging rules",
    "Help center adding hashtags to your videos view related public videos hashtag pages",
    "說明中心 如何為文章加上標籤 讀者 瀏覽相同標籤的文章 標籤使用規範",
    "Contributor guidelines relevant tags on your own public projects discover other projects by tag",
)
# 閱讀用的公開目錄。只搜尋站方提供的分類索引，不帶入使用者指定詞。
_ROTATION[CATALOG] = (
    'Browse books by tag "popular tags" fiction history poetry library tag cloud',
    'Explore photos "popular tags" photography landscape nature all time tags',
    'Browse tags popular questions programming tags Python JavaScript newest name',
    'Browse music by tags most popular tags genres rock electronic jazz hip hop',
    '熱門標籤 標籤總覽 所有標籤 文章 閱讀 文化 生活 標籤雲',
    'Explore tags design illustration photography art browse all tags',
    'Popular tags directory bookshelves books fantasy fiction all tags',
    'Browse topics A to Z public research topics subject index science education',
    '閱讀 書籍 標籤分類 熱門標籤 小說 歷史 文學 藝術',
    'Browse all podcast tags most popular tags education culture arts news',
)
# 只搜尋作者管理自己部落格的官方文件，不傳送客戶資料或查詢單一標籤。
_ROTATION[AUTHORS] = (
    'blogging help center "create a new tag" "tag page" your blog posts editor',
    'official support add new tags to your posts automatically generated tag archive pages on your site',
    '部落格 官方說明 新增文章 自訂標籤 自動建立標籤頁面 公開文章 編輯器',
    'blog support "tag pages" add new tags to your own articles public posts write a post',
    'blog help center "write a post" create new tags post editor tag archives for your blog',
    '部落格 說明中心 撰寫文章 新增標籤 自動產生標籤彙整頁 文章設定',
    'personal publishing platform help "new tag" "tag archive" public blog posts editor',
    'help center your site automatically creates a page for each tag add tags in your post editor',
)
# 只查作者使用說明和跨作者彙整規則，不搜尋個別標籤頁或提交端點。
_ROTATION[SITEWIDE] = (
    'official help center "hashtag page" add hashtags to your own public posts everyone other people',
    'creator help "hashtag" "results page" all videos from different creators same hashtag video description',
    'photos community official help "tag pages" photos from everyone add relevant tags to your photos',
    'creative community official support "tag page" artwork from all artists add tags to your work',
    '官方說明中心 新增主題標籤 公開貼文 標籤頁面 不同使用者 相同標籤 所有人的作品',
    'publishing community help center "tag page" all stories by different authors adding a tag to your story',
    'social media official help "hashtag pages" public posts anyone see add hashtag to your post',
    'community writing official help center tagging your posts "tag pages" all blogs public posts',
    'help center "tag pages" tags on your written articles discover stories by other writers public writing community',
    '創作平台 官方說明 如何為自己的公開文章新增標籤 同一標籤頁 收錄不同作者的文章',
)
TOPICS = {MIXED: ("跨主題探索", _ROTATION[MIXED][0])}
TOPICS[SITEWIDE] = ("全站公開標籤", _ROTATION[SITEWIDE][0])
TOPICS[CATALOG] = ("公開標籤目錄", _ROTATION[CATALOG][0])
TOPICS[AUTHORS] = ("作品加標籤", _ROTATION[AUTHORS][0])
TOPICS[TAGS] = ("官方標籤功能", _ROTATION[TAGS][0])
TOPICS.update({k: (_QUERIES[k][0], _ROTATION[k][0]) for k in ("zh", "en", "article", "portfolio", "profile")})


def round_count(value):
    if str(value) not in {str(n) for n in ROUND_OPTIONS}:
        raise ValueError("搜尋輪數請選擇 1、3 或 5 輪。")
    return int(value)


def rotation(topic, offset, count):
    pool = _ROTATION[topic]
    for i in range(round_count(count)):
        yield pool[(offset + i) % len(pool)]
