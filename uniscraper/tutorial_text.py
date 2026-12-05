# -*- coding: utf-8 -*-
"""应用内教程全文。

结构：TUTORIAL_SECTIONS = [(标题, [(类型, 文本), ...]), ...]
类型：h2 小节标题 / p 段落 / li 列表行 / code 代码或路径 / warn 注意 / step 操作步骤
"""

TUTORIAL_SECTIONS = [
    ("五分钟上手（第一次用必读）", [
        ("p", "目标：3 分钟内抓下第一个网页，看到产出文件。跟着点就行，不用改任何配置。"),
        ("step", "第 1 步：双击桌面图标打开 UniScraper，第一次会弹出 4 步新手引导，看完点\"完成\"。"),
        ("step", "第 2 步：应用默认停在\"抓取\"页，网址框里已经填好练习网站 https://books.toscrape.com/（一个专门给爬虫练手的书店，随便抓不犯规）。"),
        ("step", "第 3 步：直接点右侧绿色大按钮\"开始抓取 ▶\"（或按 Ctrl+回车）。底部日志开始滚动，每抓一页\"结果\"页实时多一行。"),
        ("step", "第 4 步：抓完（默认 20 页上限）会弹通知，\"结果\"页点\"📂 打开输出目录\"——里面就是产出。"),
        ("p", "你会在输出目录看到：results.json（结构化数据）、results.csv（表格）、pages/ 下一页一篇 Markdown、"
              "results.html（HTML 报告，双击浏览器打开最直观）。到这里你已经会用它了。"),
        ("warn", "如果一步都没抓到：90% 是系统代理残留问题，看\"排错手册\"第 1 条。"),
    ]),

    ("界面总览（十个页签）", [
        ("p", "左侧是导航栏，从上到下十个页签。抓取页从上到下分四块：网址栏、选项卡（7 行开关与下拉）、运行日志、进度条。"),
        ("li", "🏠 抓取——主战场：输入网址、选模式、开下载开关、看日志与进度。"),
        ("li", "📊 结果——抓到的每一页实时上表；双击看正文和媒体清单；顶部能生成 HTML 报告、复制链接、导出 CSV。"),
        ("li", "📋 任务——批量队列：粘贴多个网址排队抓，支持从 txt 文件导入、失败自动重试、一键重试失败项。"),
        ("li", "⏰ 定时——每隔 N 分钟自动重抓一个网址（应用开着才生效）。"),
        ("li", "🧩 插件——管理已装插件，启用/停用/删除/新建模板/从文件或 URL 安装。"),
        ("li", "🛒 市场——插件市场，本地目录 / index.json / 远程 URL 都能当来源。"),
        ("li", "🕘 历史——每次任务留档（含耗时），一键重抓或打开当时的输出目录。"),
        ("li", "📈 统计——总任务数、成功率、累计页数、近 7 天柱状图。"),
        ("li", "📖 教程——就是本页。"),
        ("li", "⚙️ 设置——深浅色（可跟随系统）、主题色、通知开关、环境体检、清空输出目录。"),
    ]),

    ("抓取页每个选项详解", [
        ("h2", "第一行：模式 / 输出格式 / 并发"),
        ("li", "多页爬取——从入口网址出发，跟着站内链接一层层往外抓。适合栏目页、列表页、整站。"),
        ("li", "单页抓取——只抓当前这一个网址。适合一篇具体文章、一个视频页。"),
        ("li", "输出格式 all=全部格式都出；md=只要 Markdown；json/jsonl=程序处理用；csv/xlsx=表格；report=单文件 HTML 报告（最直观，适合分享）。"),
        ("li", "并发 1~8——同时抓几页。并发 4 + 间隔 0.5 秒是效率与礼貌的平衡点；对小站请保持并发 1~2。"),
        ("h2", "第二行：页数 / 层数 / 间隔"),
        ("li", "最多页数——到数就停。第一次爬陌生站建议先设 10，看看结果对不对再放大。"),
        ("li", "链接层数——从入口往外走几层。0=只抓入口；1=入口+它直接链接的页面（默认）；2=再往外一层，页数会指数增长，务必配合\"最多页数\"。"),
        ("li", "间隔秒——每次请求的等待时间。1 秒是默认礼貌值；抓自己网站想快可以 0.5；对方有限流就加大。"),
        ("h2", "第三行：三个稳定相关开关"),
        ("li", "绕过系统代理——忽略 Windows 系统代理（含注册表残留）。本机 127.0.0.1:33210 代理半死，保持开启。"),
        ("li", "保存原始HTML——额外存一份网页源码到 html/ 目录，方便自己二次处理或对账。"),
        ("li", "忽略HTTPS证书——只给证书过期的内网老系统用，公网站点不要开。"),
        ("h2", "第四行：七个下载与范围开关"),
        ("li", "rel=next翻页——列表页如果用 <link rel=next> 声明下一页，勾上会自动翻页连抓。"),
        ("li", "跨域名——默认只爬入口同一个域；勾上后外链也会跟（容易越爬越远，慎用）。"),
        ("li", "忽略robots——跳过对方 robots.txt 限制。不推荐，除非你确认合法合规。"),
        ("li", "增量模式——把抓成功的 URL 记进本地数据库，重跑时自动跳过。适合每天定时重抓整站，只拿新增内容。"),
        ("li", "sitemap模式——网址填 https://站点/sitemap.xml，按列表抓全站（支持一层 sitemap 索引）。"),
        ("li", "下载图片——页面里的图片批量存到输出目录 assets/，自动挑 srcset 里分辨率最大的高清版。"),
        ("li", "下载视频/音频——自动识别 mp4/m3u8/DASH/B站式音画分离流并下载到 media/。"),
        ("li", "下载文档/文件——PDF/Word/Excel/PPT/CSV/EPUB/ZIP/RAR/7Z/APK 等 70+ 种扩展名自动识别下载。"),
        ("li", "下载所有文件——兜底模式：不限扩展名，逐个探测链接的真实响应类型，是文件就下（最全但每个链接多一次探测，稍慢）。"),
        ("h2", "第五行：轨道 / 清晰度 / JS渲染"),
        ("li", "轨道（仅视频）——画面+声音=完整视频；仅画面=无声视频；仅声音=把音频抽出来（提取 BGM 就用它）。分轨需要电脑上有 ffmpeg。"),
        ("li", "清晰度——最高/1080/720/480/360/最低。B站这类多清晰度站点会按你的选择拿对应码率的流。"),
        ("li", "JS渲染 never/auto/always——很多现代网页正文靠 JavaScript 生成，静态抓不到。装了 playwright 后选 auto：静态正文太短时自动开无头浏览器补抓。未安装时此项灰掉。"),
        ("h2", "第六行：过滤与导出字段"),
        ("li", "只抓包含——正则，URL 命中才抓。例：只抓文章页填 /article/ 或 .html；多个条件用逗号隔开（任一命中即可）。"),
        ("li", "排除包含——正则，URL 命中就跳过。例：排除登录页和标签页填 login,tag,search。"),
        ("li", "导出字段——csv/xlsx 只导这些列。可用列：url, final_url, status, title, description, author, publish_time, text, link_count, image_count, table_count, media_count。例：url,title,publish_time。"),
        ("h2", "第七行：cookies"),
        ("li", "需要登录才能看的页面，把浏览器里的 cookies 导出成 JSON（{\"名\":\"值\"} 格式）选进来。"
              "获取方法：Chrome/Edge 按 F12 → 应用(Application) → Cookies → 复制目标站需要的键值对，存成 JSON 文件。"),
    ]),

    ("场景教程（逐步操作）", [
        ("h2", "场景 1：抓一篇文章的正文"),
        ("step", "抓取页 → 粘贴文章网址 → 模式选\"单页抓取\" → 格式选 report。"),
        ("step", "点\"开始抓取\"。完成后结果页双击该行直接读正文，或点\"生成HTML报告\"得到可分享的单文件网页。"),
        ("li", "要点：正文/标题/作者/发布时间/图片/表格全自动；正文太短会自动触发 JS 渲染兜底（需 playwright）。"),
        ("h2", "场景 2：爬一个栏目或整站"),
        ("step", "模式选\"多页爬取\"；最多页数先设 10 试水，链接层数 1。"),
        ("step", "看结果对不对：如果抓回来一堆登录页/标签页，在\"排除包含\"填 login,tag,search；只想要文章就在\"只抓包含\"填 /article/ 或 .html。"),
        ("step", "没问题后放大：最多页数 200、层数 2、并发 2~4、格式 xlsx + 字段 url,title,publish_time。"),
        ("li", "常见坑：层数 2 以上页数会指数增长，一定要配合\"最多页数\"；整站大爬请勾\"增量模式\"，断点重跑不重复。"),
        ("h2", "场景 3：下载视频（可只要画面或只要声音）"),
        ("step", "勾\"下载视频/音频\"；轨道选\"画面+声音\"（完整）/\"仅画面\"（无声）/\"仅声音\"（只要音频）。"),
        ("step", "清晰度默认最高；点开始，底部进度条实时走动；文件在输出目录 media/ 下。"),
        ("li", "支持：mp4/webm/flv 直链（自动带 Referer 防盗链）、m3u8 直至 AES-128 加密流（需 ffmpeg）、DASH、B站式音画分离流（playinfo 自动配对）。"),
        ("li", "电脑上有 ffmpeg（本机已装 8.x）会自动合成 mp4；没有 ffmpeg 也能下 mp4 直链和非加密 HLS（合成 .ts）。"),
        ("li", "排错：403=需要登录 cookies；下载的 mp4 没有声音=轨道选成了\"仅画面\"；m4a 播放不了=用 VLC 或 PotPlayer。"),
        ("h2", "场景 4：批量下载图片"),
        ("step", "勾\"下载图片\"，正常抓取。图片在 assets/ 下，自动按 URL 哈希命名不重不漏，报告里有缩略图墙。"),
        ("h2", "场景 5：批量下载文档 / 压缩包 / 安装包"),
        ("step", "勾\"下载文档/文件\"——PDF、docx、xlsx、pptx、csv、epub、zip/rar/7z、apk/exe/msi、字体字幕等 70+ 种扩展名自动识别。"),
        ("step", "链接没有扩展名（如 /download?id=1）？勾\"下载所有文件\"，会探测每个链接的真实响应类型，是附件就下。"),
        ("h2", "场景 6：批量队列"),
        ("step", "\"任务\"页文本框里粘贴多个网址（每行一个）→ \"加入队列\" → \"开始队列\"。"),
        ("step", "也可以\"导入文件\"读 txt/csv（每行一个网址，Tab 后面的内容当备注忽略）。每行实时显示状态和已抓页数。"),
        ("li", "失败处理：单任务失败自动重试一次；仍失败的进\"重试失败项\"，也可以从输出目录 failed.txt 里看到全部失败原因。"),
        ("h2", "场景 7：定时自动抓取"),
        ("step", "\"定时\"页 → 添加 → 填网址和间隔分钟（如 60）。到点自动按抓取页当前选项执行。"),
        ("li", "配合\"增量模式\"就是监控页面更新：每小时重抓，只有新增/变化的页面才下载。"),
        ("warn", "定时只在应用打开时生效；关掉应用就暂停，不会常驻后台、不会有开机自启。"),
        ("h2", "场景 8：sitemap 全站"),
        ("step", "勾\"sitemap模式\"，网址填 https://站点/sitemap.xml，最多页数调大（如 500）。"),
        ("h2", "场景 9：需要登录的站点"),
        ("step", "浏览器登录目标站 → F12 → Application → Cookies → 复制需要的键值对，做成 {\"键\": \"值\"} JSON 文件。"),
        ("step", "抓取页 cookies 处选择该文件再抓。视频站 403 基本都是缺登录态。"),
        ("h2", "场景 10：JS 渲染的站点（单页应用）"),
        ("step", "命令行执行：pip install playwright，然后 python -m playwright install chromium（浏览器默认装 C 盘用户目录；想装 D 盘先 set PLAYWRIGHT_BROWSERS_PATH=D:\\pw-browsers）。"),
        ("step", "装好后抓取页 JS渲染 选 auto：静态正文不足 80 字时自动开无头浏览器补抓，两次结果取更优。"),
        ("li", "装了 playwright 后\"设置 → 环境体检\"里对应项会变绿，JS渲染下拉框也会解除灰色。"),
    ]),

    ("输出文件与字段详解", [
        ("h2", "输出目录结构"),
        ("code", "输出目录/\n"
                 "├─ results.json    全部结构化数据（含插件 data）\n"
                 "├─ results.jsonl   每页一行，流式处理用\n"
                 "├─ results.csv     表格（utf-8-sig，Excel 直接开）\n"
                 "├─ results.xlsx    Excel 版（需 openpyxl）\n"
                 "├─ results.html    卡片式报告（缩略图+正文预览，可分享）\n"
                 "├─ pages/*.md      每页一篇 Markdown\n"
                 "├─ assets/         下载的图片\n"
                 "├─ media/          下载的视频/音频/文件\n"
                 "├─ html/           原始网页源码（勾选后）\n"
                 "└─ failed.txt      失败清单（有失败才有）"),
        ("h2", "每页记录的字段"),
        ("li", "url / final_url——请求地址 / 重定向后最终地址；status——HTTP 状态码。"),
        ("li", "title / description / author / publish_time——标题、描述、作者、发布时间（自动识别）。"),
        ("li", "text / markdown——纯正文与带格式的 Markdown。"),
        ("li", "links——全部链接（已转绝对地址、去重、滤掉 mailto 等）；images——图片（含懒加载与 srcset 高清版）。"),
        ("li", "tables——表格二维数组；media.items——视频/音频/文件清单（fmt=格式，kind=类别，下载后带 saved 路径）；media.embeds——iframe 嵌入。"),
        ("li", "next——rel=next 翻页地址；meta——页面全部 meta 标签；data——插件抽取的结构化数据；warnings——异常提示。"),
    ]),

    ("插件开发完整指南", [
        ("p", "插件 = 一个带 MANIFEST 的 .py 文件，丢进插件目录立即生效。用于按站点定制抽取、改请求、改结果、对接下游。"),
        ("h2", "最小可用插件"),
        ("code", "# plugins/my_first.py\n"
                 "MANIFEST = {\n"
                 "    \"name\": \"my_first\",          # 必填，全局唯一\n"
                 "    \"version\": \"0.1.0\",\n"
                 "    \"description\": \"把标题转大写演示\",\n"
                 "    # \"match\": [r\"books\\\\.toscrape\\\\.com\"],  # 可选：只对这些网址生效\n"
                 "}\n"
                 "\n"
                 "def extract(ctx, page, html):\n"
                 "    page[\"data\"][\"title_upper\"] = (page.get(\"title\") or \"\").upper()"),
        ("step", "保存后到\"插件\"页点\"刷新\"（或重启应用）→ 看到它并处于\"启用\"→ 抓任意页面，results.json 的 data 字段里就有 title_upper。"),
        ("h2", "五个钩子：触发时机与能做什么"),
        ("li", "before_request(ctx, req)——请求发出前。req={\"url\",\"method\",\"headers\",\"data\"} 可直接改：加请求头、换 URL、塞签名参数。"),
        ("li", "after_response(ctx, res)——拿到响应后。res.content/res.encoding 可改（解密、转码）；抛 uniscraper.core.plugins.SkipPage 可丢弃该页。"),
        ("li", "extract(ctx, page, html)——页面解析后，最常用。page 是结果字典，html 是原始源码；把定制字段写进 page[\"data\"]。"),
        ("li", "on_result(ctx, page)——每页最终结果产出后（正文/链接/插件 data 全就绪）。适合写库、推送、落盘。"),
        ("li", "on_error(ctx, err)——某页失败时，err 是 FetchError（.url/.status/.reason）。适合记日志、告警。"),
        ("h2", "MANIFEST 字段"),
        ("li", "name 必填且唯一；version/description/author 选填；match 是正则列表——不填对所有页面生效，填了只对 URL 命中的页面生效（站点级插件必配）。"),
        ("h2", "安装与分发"),
        ("li", "安装方式：插件页\"从文件安装\"（.py/.zip）、\"从URL安装\"（直链/git 仓库）、或直接把文件丢进插件目录。"),
        ("li", "做成市场：目录里放 index.json：{\"plugins\":[{\"name\",\"version\",\"description\",\"url\"}]}，市场页填这个目录或 URL 即可列出并一键安装。"),
        ("h2", "调试与常见坑"),
        ("li", "插件抛异常不会弄垮抓取，只会进日志（-v 或 GUI 日志可见）；SkipPage 除外。"),
        ("li", "改了插件代码要\"刷新\"才会重新加载；模块名冲突时改文件名即可。"),
        ("li", "page[\"data\"] 会自动出现在 JSON/MD/XLSX 导出里——定制字段的最佳出口。"),
    ]),

    ("命令行完整参考", [
        ("p", "GUI 之外保留完整命令行（适合写脚本、服务器定时任务）。在安装目录或源码目录执行："),
        ("code", "python main.py grab <网址>         抓单页\n"
                 "python main.py crawl <网址>        多页爬取\n"
                 "python main.py plugin list|install|new|remove|enable|disable|info|market\n"
                 "python main.py selftest [--online] 内置自检（不联网也可跑；数量以运行输出为准）"),
        ("h2", "常用参数（grab / crawl 通用）"),
        ("code", "--format md|json|jsonl|csv|xlsx|report|all   输出格式\n"
                 "--out 目录                                    输出位置\n"
                 "--save-html                                   保存原始 HTML\n"
                 "--download-assets                             下载图片\n"
                 "--download-media [--media-track both|video|audio] [--media-limit N] [--media-max-mb N]\n"
                 "--download-files / --download-any-file        文档文件 / 任意文件兜底\n"
                 "--render auto                                 JS 渲染兜底\n"
                 "--cookies cookies.json                        登录态\n"
                 "--timeout 15 --retries 3 --delay 1 --workers N\n"
                 "--proxy http://... --no-env-proxy --insecure --ua \"...\""),
        ("h2", "crawl 专属"),
        ("code", "--depth 1 --max-pages 20        层数与页数上限\n"
                 "--include 正则 --exclude 正则    URL 过滤（可多次）\n"
                 "--sitemap                        sitemap 模式\n"
                 "--incremental [--state data/state.db]  增量去重\n"
                 "--any-domain / --no-robots      跨域 / 忽略 robots"),
        ("h2", "实用组合示例"),
        ("code", "# B站视频只要音频\n"
                 "python main.py grab \"https://www.bilibili.com/video/BV1GJ411x7h7\" --download-media --media-track audio\n\n"
                 "# 整站增量抓取，导出 Excel 只要三列\n"
                 "python main.py crawl https://books.toscrape.com/ --workers 2 --incremental --format xlsx --fields url,title,publish_time\n\n"
                 "# sitemap 全站 + 文档全收\n"
                 "python main.py crawl https://example.com/sitemap.xml --sitemap --download-any-file --max-pages 500"),
    ]),

    ("排错手册（按现象查）", [
        ("h2", "一页都没抓到 / 全部报 SSLError: UNEXPECTED_EOF"),
        ("li", "原因：系统（注册表）代理残留指向已失效的本地代理。解决：抓取页保持\"绕过系统代理\"开启；还不行先去\"设置→环境体检\"跑一次看网络连通状态。"),
        ("h2", "正文很短或是空的"),
        ("li", "页面靠 JS 渲染：装 playwright 后 JS渲染选 auto；或该页需要登录：配 cookies；或内容在 iframe 里：去 media.embeds 看嵌入地址。"),
        ("h2", "视频下载 403 / 拿不到"),
        ("li", "多数视频站要登录态或风控：配 cookies；个别 CDN 校验 Referer（已自动带）；DRM 加密（Widevine）的付费流不支持，这是法律与技术边界。"),
        ("h2", "下载的视频没有声音 / 想单独要音频"),
        ("li", "轨道选错了：\"仅画面\"就是无声的；重抓选\"画面+声音\"或\"仅声音\"。分轨功能需要 ffmpeg（环境体检可确认）。"),
        ("h2", "某个文件没被下载"),
        ("li", "先看输出目录 failed.txt 有没有它及原因；扩展名不在 70+ 列表里且链接无后缀时，勾\"下载所有文件\"走探测兜底；超过 --media-max-mb 上限的大文件会被跳过并记录。"),
        ("h2", "CSV 用 Excel 打开乱码"),
        ("li", "不会——已按 utf-8-sig 带 BOM 写出。若用旧版 WPS 仍乱码，先开一个空 Excel 再\"数据→从文本导入\"。"),
        ("h2", "爬取太慢 / 想更快"),
        ("li", "提速三件套：并发 2~4、间隔 0.5、增量模式（重跑只抓新增）。对目标站保持礼貌，别把人家打挂。"),
        ("h2", "插件不生效"),
        ("li", "插件页看状态是否\"启用\"、是否被 match 正则挡住、日志里有没有插件报错；改完代码记得点\"刷新\"。"),
        ("h2", "想彻底重置"),
        ("li", "设置页\"清空输出目录\"清结果；删除 data/ 目录清历史/统计/增量库/会话；卸载程序不影响这两类数据。"),
    ]),

    ("礼仪与合规", [
        ("li", "默认遵守 robots.txt、默认限速 1 秒/页——这是对目标站最基本的尊重，请勿用 --no-robots 做违规抓取。"),
        ("li", "只抓取你有权访问的数据；尊重版权：下载的音视频与文档仅供个人学习研究。"),
        ("li", "不要对同一站点高频重试；登录态（cookies）不要分享给他人。"),
        ("li", "本工具仅供合法用途：公开数据采集、个人备份、研究与自动化。",),
    ]),

    ("快捷键速查", [
        ("li", "Ctrl+回车——开始抓取；Esc/停止按钮——中途停止。"),
        ("li", "Ctrl+1 ~ Ctrl+9——切到对应页签；F1——打开本教程。"),
        ("li", "结果页搜索框实时过滤；双击任意行看正文与媒体清单。"),
    ]),
]
