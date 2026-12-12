# 喵喵呱呱找星星

**FroggyandCatty-Find_A_Star** 是一个在本机运行的小天体搜索与复核工作台。它能从 Pan-STARRS 连续曝光中找出移动的光点，把不同夜晚的观测连成候选轨道，再用原图和星历核查目标身份。

[快速开始](#快速开始) · [跨夜搜索](#跨夜搜索) · [单夜工作台](#单夜工作台) · [自选天区](#自选天区与巡视计划) · [批次管理](#运行或恢复盲搜批次) · [查证结果](#如何读查证结果) · [署名依据](#查看候选的署名依据)

## 跨夜巡天工作台

![跨夜巡天工作台的三张任务卡，依次显示星表摄取、轨道链接的时间窗口和按需取图复核进度](docs/screenshots/cross-night-workbench.jpg)

| 功能 | 可以做什么 |
| --- | --- |
| 星表摄取与快筛 | 导入 MPC 的孤立短轨迹或 PS1 DR2 的单次探测，结合轨道根数和已发表的观测筛查已知天体。 |
| 跨夜轨道链接 | 选择主带、近地或外太阳系，按时间窗口拟合轨道。每个小方格代表一个窗口，悬停可查看日期和耗时。仅有两晚观测的轨链可以[留待补点](#历史星历短弧和待补证据)。 |
| 按需取图与 Sol 复核 | 为选中的轨链取图、检查掩膜，按需启动模型判读和星历核查。点击「待终审」或「待重试」可直接筛选对应轨链。 |

图中 **674 / 674** 表示链接批次的 674 个时间窗口已全部算完，右侧 **1 / 1** 表示本轮选中的 1 条轨链已处理完。两项任务分别计数，可以独立暂停和继续。

### 从候选队列选取一条轨链

左侧可按批次和状态筛选，按拟合残差或观测弧长排序，也可输入轨链编号直接查找。右侧展示初轨参数和每晚的影像覆盖情况。

![候选轨链队列与轨链审阅台，右侧打开已知小行星 Shindo 的三晚观测对照](docs/screenshots/linkage-review.jpg)

这里打开的是已知小行星 **(21390) Shindo** 的独立对照，未计入盲搜结果。它有 3 晚、11 个实测点，观测弧长约 12 天。第一晚另有 1 帧由轨道回推，后两晚的标签分别提示「原图未收录」和「缺图」。

### 对照原图、静态底图和差分图

选中一个夜晚后，可切换同夜曝光、闪烁播放、放大图像或叠加掩膜。下面展示第一晚的「缺帧回推」画面。

![Shindo 回推帧的三联图。黄色虚线框内，单次曝光与近似差分图都有亮点，静态底图同一位置接近背景](docs/screenshots/image-comparison.jpg)

从左到右看，**Warp** 单次曝光在预测位置附近有亮点，**Stack** 静态底图的同一位置接近背景，**Diff** 近似差分图仍保留亮点。黄色虚线框标出回推位置，蓝色十字标出预测中心。有实测位置的帧还会显示红圈。**回推帧只提供目视佐证，不增加实测点数。**

### 从位置残差回查原始观测

![残差与天测页的散点图，横轴为 UTC 时间，纵轴为观测位置相对拟合轨道的角距离，单位为角秒](docs/screenshots/residuals.jpg)

每个点对应一次实测，位置越高，实测位置与轨道预测的偏差越大。图中第二晚的点最分散，可以在工作台点击较高的点，跳回对应时刻核对测量和影像覆盖。再切到「Sol 与星历」，逐夜查看 SkyBoT、MPChecker、SB-Ident 和 Horizons 的结果，区分已知匹配、未匹配和查询失败。

> 这是独立研究工具。星历未匹配的目标仍需人工复核。工作台不会自动向小行星中心（MPC）提交观测。

## 快速开始

使用 Python 3.12。在项目根目录打开终端，按系统选择以下命令。

### Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\panstarrs.cmd
```

安装完成后也可以双击 `panstarrs.cmd`。启动器优先使用项目中的 `.venv`，如果没有则查找 Codex 捆绑的 Python，最后尝试系统的 `python` 命令。

### macOS 和 Linux

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python survey.py serve --open
```

工作台只监听本机回环地址。浏览器会打开「跨夜搜索」，可从顶部切换到「单夜图组」。首次启动时台账为空。按 `Ctrl+C` 停止服务。下文的 Windows 命令在其他系统上可将 `.\panstarrs.cmd` 替换为虚拟环境中的 `python survey.py`。

### 第一次试用

先运行 `.\panstarrs.cmd status` 查看本地状态。要试用取图功能，可以用以下命令查询同一天区的历史曝光，再下载一组 256 像素的对照图。重新打开工作台，在「单夜图组」逐帧切换查看。这个例子需要访问巡天档案，无需调用模型。

```powershell
.\panstarrs.cmd discover --ra 180.06474 --dec -0.31564 --start 2014-12-07 --end 2014-12-07
.\panstarrs.cmd fetch --ra 180.06474 --dec -0.31564 --start 2014-12-07 --end 2014-12-07 --size 256 --role control
```

### 本地数据与可选服务

- **本地运行**　工作台把台账、影像、候选、日志和导出包保存在 `data/`。Git 忽略该目录。迁移或备份时请另行保存它。FITS 和 PNG 影像共用 50 GB 配额，数据库与星表另占空间。
- **在线查证**　下载影像、同步星表及查询星历需要网络。服务超时的记录可以续查。
- **自动图像复核**　需要配置好 Codex CLI，并能访问支持图像输入的 `gpt-6.2-sol`。FITS 初筛在本机完成，启动模型复核后，程序会将候选窗口组成的 PNG 矩阵发给模型服务，使用 `max` 推理。可先单独运行 FITS 初筛。

## 测试与数据来源

在已激活的虚拟环境中运行以下命令。Windows 也可直接使用 `.\.venv\Scripts\python.exe` 代替 `python`。

```bash
python -m unittest discover -s tests -p "test_*.py"
```

测试无需既有搜索台账。已知小行星 (21390) Shindo 的[测试样本](tests/fixtures/shindo-2014.json)保留了 [MPC 观测接口](https://docs.minorplanetcenter.net/tutorials/notebooks/mpc_tutorial_api_observations/)和 [MAST 的 Pan-STARRS1 DR2 星表](https://outerspace.stsci.edu/spaces/PANSTARRS/pages/298812394/PS1%2BDatabase%2Bobject%2Band%2Bdetection%2Btables)的来源信息。感谢巡天团队、各观测台站和数据档案维护者提供观测及检索服务。

`tests/benchmark_*.py` 是独立的基准测试。合成轨道实验可运行 `python tests/benchmark_link_recovery.py`。已知天体回收实验首次运行需加 `--fetch`，F51 年度回放需要本地 ITF 与星表缓存。

## 跨夜搜索

双击 `panstarrs.cmd` 打开「跨夜搜索」，也可从顶部切回单夜图组。已有旧版工作台占用 8765 端口时，启动器会尝试后续端口。下面的命令演示如何从星表摄取开始，运行一个主带搜索批次并分步复核。网页操作见[跨夜巡天工作台](#跨夜巡天工作台)。

```powershell
.\panstarrs.cmd ingest-itf --stations F51,G96 --start 2014-06-01 --end 2014-06-30
.\panstarrs.cmd ingest-ps1 --ra 230.34433 --dec -18.45401 --radius 0.05
.\panstarrs.cmd sync-mpcorb
.\panstarrs.cmd link-run mba-june --start 2014-06-01 --end 2014-06-30 --regime main-belt --workers 2
.\panstarrs.cmd link-status --run mba-june
.\panstarrs.cmd review-linkages mba-june --images-only --limit 5
.\panstarrs.cmd review-linkages mba-june --sol-concurrency 2 --limit 5
```

- ITF 支持本地 MPC80 文本或 gzip，可用 `ingest-itf --file 文件`。PS1 支持单锥查询、黄道网格与 `ingest-ps1 --file 文件.csv`。CSV 需要完整的 mean/detection 联查记录，包含 objID、nDetections、nStackDetections、qualityFlag 及逐帧测量与质量字段。TAI 曝光中点按历元换算成 UTC。批量对象查询使用 MAST TAP。单锥例子位于已知天体 Shindo 的历史视场。
- 新台账在 `data/linkages.sqlite3`。原有 `search-ledger.sqlite3` 继续供单夜入口使用。链接批次冻结当时的输入清单。用 `link-pause 批次名` 请求在当前窗口结束后暂停，再以同名同参数继续。新导入的数据需使用新批次名。主带与近地任务使用 21 天窗口、7 天步长。外太阳系使用 90 天窗口、30 天步长。可选 `--year-precovery` 搜索相隔约一年的补点。
- 已安装 MPCORB 时，程序按实际观测台站与时刻投影二体星历。离根数历元很远的近邻保留作提示。短轨迹在距离与径向速度网格上进行聚类，再检验天球残差并尝试从其他夜晚补点。两个夜晚各有短轨迹才能起轨，孤立单点可以补弧。轨道为含光行时的日心二体初轨，短弧可能有多个可行解。
- 每条轨链可以先只取图。对于公开档案有覆盖的 F51 历元，保存 Warp、原生位掩膜、Stack、配准后的近似差分图及同夜漏报曝光。其他台站的实测点也参与定轨和星历查证。公开 DR2 的天空、时段、波段实际覆盖各有不同。工作台保留缺图、掩膜未知和服务失败的原因。
- `review-linkages` 按来源确定人工终审资格。含 PS1 匿名测点的轨链需要至少两个独立夜晚的实测原图、Sol 对这些夜晚的支持，以及逐夜多源未匹配回执。三夜及以上的纯 MPC ITF 新轨链默认直接查星历。覆盖全部原台站实测点的逐夜未匹配回执可使轨链进入「纯 ITF 天测 · 待终审」。
- 在轨链审阅台点击「重跑复核」，或用 `review-linkages 批次 --gid 轨链ID --images-only`，会逐点检查相符曝光。遇到 F51 的 w 波段等 DR2 未收录的曝光，程序按实测坐标另取公开叠加星图，可在对应历元查看和下载 PNG。静态参考星图只供定位天区，Sol 判读和可用原图夜数均使用单次曝光。[NASA 与夏威夷大学的档案说明](https://nssdc.gsfc.nasa.gov/archive/mou/NSSDCA_PanSTARRS_MOU.pdf#page=2)
- 从详情页「导出终审包」或运行 `export-mpc 轨链ID --format ades,mpc80` 可取得 `observations.psv`、`observations.mpc80`，含 ITF 测量时还有逐字保留的 `original-itf.mpc80`。报告记录终审依据、实际可用图像夜数与待补星历来源。所有导出测量均来自实测，ITF 测量沿用原台站的归属。包供人工用 Find_Orb 核查，提交和认定由人工及 MPC 处理。
- 旧图组的待判、查证失败和未匹配候选会保留整组曝光。可用 `restore-evidence 图组ID --candidate C01` 补回先前被清理的曝光与掩膜，附加 `--deep` 可再查星历。`clean-hold-locks` 在 Windows 清理已关闭且为空的旧图像锁；新锁在释放后自动清理。

### 历史星历、短弧和待补证据

- 新批次默认至少三晚进入自动图像复核。成功拟合的两晚种子仍留在台账中。导入其他夜晚后，可运行 `panstarrs.cmd recover-holds 源批次 新批次 --workers 4`，在新冻结的星表上只给这些种子补点。也可用 `review-linkages 源批次 --gid 轨链ID` 检查单个短弧。旧批次保留原有搜索参数。
- 多窗口链接使用独立进程。同夜匿名探测按实际曝光间隔配对，能合并的共线点组成一条轨迹。默认主带匿名种子使用最长 2 小时、最高 100″/小时；外太阳系最长 6 小时、最高 40″/小时；近地最长 6 小时、最高 300″/小时。`link-run --wide-pairs` 可对任一范围恢复 6 小时、300″/小时的配对搜索。已命名 ITF 短轨迹和单点轨道回捞使用原有测量与门槛。
- 新批次每窗按状态空间距离得分，优先尝试最相容的两夜种子。含 PS1 测点的两夜种子默认最多尝试 1000 次定轨，可在「链接参数」或用 `--ps1-pair-budget N` 设置，0 表示不限。纯 ITF 配对和三夜种子均保留。窗口提示和任务日志记录实际尝试数与预算跳过数，跳过的配对未做定轨。续跑沿用冻结预算，升级前的批次沿用不限额。
- 可用 `sync-mpcorb --file 历史MPCORB文件 --epoch-date YYYY-MM-DD` 并存不同历元的根数。程序按观测日期选库，同夜多站共享粗筛树，近距离或可能快速移动的对象另外检查，最终在实际台站和时刻核对。缺乏可靠的相邻历元根数时显示 `deferred`，观测仍参与盲搜。需要检查远历元二体提示时可显式运行 `filter-known --start 日期 --end 日期 --distant-hints`。
- 大面积 PS1 搜索前，可在「星表摄取与快筛」选择「MPC 已发表编号天测」，导入相应观测年份的本地 MPC80 文件，也可运行 `import-known-observations --file 已发表观测.mpc80`。建立新批次时，快筛同时使用该索引与本机已核实的实测帧，逐站点比对 UTC 时刻、位置和运动。至少三个独立历元一致才标记 `observed_known`，单点近邻留作提示。窗口区显示历史根数快筛待查点数。
- 默认在取图前先查首尾观测的 SkyBoT 身份，只有该对象在全部实测历元都获得 SkyBoT 和对应台站 Horizons 的位置与运动支持时才提前结束。对照及手动取图仍可使用 `--images-only`。原生压缩掩膜按 HTTP Range 读取 FITS 压缩表与相关图块，同一进程共享最多 64 MiB 的数据块。掩膜位值以实际像素为准。
- 缺失的图像产品单独登记和重取。已有两个实测夜晚可供判断时，个别辅助帧缺失仍可进入 Sol。短轨链可共享一次 4×4 原像素三联矩阵，逐条保存组号、逐历元票和调用回执。差分图有至少 20 个独立匹配亮源时，用各亮源的积分流量比估计比例。匹配不足时，程序读取零点与曝光时间，Stack 依次采用 `FPA.ZP`、`ZPT`、PS1 标准零点 25。头部标定要求 Warp 有测光零点。诊断记录匹配数和实际标定参数，重处理可从已有 FITS 生成新版差分图。[MAST 的 PS1 Stack 标定说明](https://outerspace.stsci.edu/spaces/PANSTARRS/pages/298812339/PS1%2BStack%2BImages)
- 默认逐夜核查每次实测的 SkyBoT 位置、该台站夜的 MPChecker 视场和近邻候选的 Horizons 精确星历。三项都查清时，历史历元的 SB-Ident 超时可留待人工终审，回执列入 `deferred_sources`。限流、其他服务错误和相容近邻仍需处理。可点「补查 SB-Ident 分区」或运行 `review-linkages 批次名 --gid 轨链ID --verify-only --require-sb-ident` 采用严格模式。每次续查最多 3 个升交点经度分区，一周内复用成功回执，只有全部覆盖后 SB-Ident 才显示查清。[JPL SB-Ident 说明](https://ssd-api.jpl.nasa.gov/doc/sb_ident.html)
- 日志抽屉可按类别下载本次任务从启动到点击下载时的完整日志。「全部流」汇集各类别当前任务。命令行任务含结构化事件，网页启动的任务还含工作进程的标准输出与错误。旧版日志按最后一份可辨认的启动标记截取事件，并提供当时保留的工作进程输出。

「Shindo 实测对照」独立展示一个人工选定的已知对象，可在网页检查哪一晚有原图、哪些曝光只留下星表证据。对照数据不计入盲搜统计。真实测量取自 [MPC 观测接口](https://docs.minorplanetcenter.net/tutorials/notebooks/mpc_tutorial_api_observations/)。人工导出使用 [MPC 的 ADES 字段说明](https://docs.minorplanetcenter.net/mpc-ops-docs/observations/valid-ades-values/)。

## 查看候选的署名依据

跨夜轨链、单夜图组和观测台账均能按贡献角色与状态筛选。每条候选分别列出本次团队的正式发现、轨道链接和天体测量依据。详情中的「实际提交者」取自具名记录。选择「署名证据」可以查阅或登记具体人员、对应曝光、两库查重结果及官方回执。登记页只写本地台账。

- ITF 记录沿用原台站与短轨迹归属。具名的跨夜关联工作可单独登记。单纯引用 PS1 DR2 星表保留巡天测量来源。独立原图天测可以逐帧登记测量者、测得的坐标与曝光中点，并附 ITF 及已发表观测两项查重证据。
- 各项状态分为「有依据」「证据待补」「本次不适用」及「官方已确认」。收到材料、接受链接、赋予临时编号和正式发现归属分别记录。已编号对象可从 MPC 名录核对原发现者。第三方姓名及其发现观测日期与本次团队信息分别展示。发现在何时观测到与署名在何时公布使用独立字段。
- 批次统计将「MPC 明确新分配编号」与正式发现、链接、测量三类本次署名回执分别计数，按唯一轨链汇总。查到已编号目标的原发现者计入该候选的第三方来源记录。新完成的时间窗口另存实测耗时，多并发时各窗口耗时可能重叠。
- 命令 `panstarrs.cmd candidate-credit --group 图组ID --candidate C01` 与 `panstarrs.cmd candidate-credit --id 轨链ID` 返回与网页及终审包一致的判断。已有本地证据变更需要读取时返回的 revision，避免旧页面覆盖新记录。`credit-sync` 可为已匹配且具有确定永久编号的对象缓存 MPC 发现归属。候选列表读取本地缓存。

规则见 [MPC 发现归属](https://docs.minorplanetcenter.net/mpc-ops-docs/astrometry/discoveries-and-credit/)、[链接提交格式](https://docs.minorplanetcenter.net/mpc-ops-docs/identifications/submission-format/) 和 [SARC 档案指南](https://docs.minorplanetcenter.net/mpc-ops-docs/data-and-services/sarc/)。

## 单夜工作台

双击 `panstarrs.cmd` 打开本地工作台，或在本目录运行下列命令。左侧选择同一天区的曝光序列，中间可闪烁、缩放和逐帧查看。右侧列出 Codex 判读、候选测量和在线查证。红圈对应每帧实际报告的像素位置。浏览器会自动刷新 Codex 刚写回的结果。[本地工作台](http://127.0.0.1:8765/)

```powershell
.\panstarrs.cmd serve --open
.\panstarrs.cmd status
```

## 运行或恢复盲搜批次

工作台顶部有「FITS 初筛」和「Sol 复核」两个任务。初筛按目标组数下载曝光并寻找运动轨迹。零轨迹组登记后立即释放 FITS 和 PNG，有轨迹的组保存原图和逐帧测量，写入 SQLite 的 `review_queue`。面板分别显示待复核组数和待判轨迹条数，可点击「查看待复核图组」逐帧查看。

积累到想处理的数量后，在「Sol 复核」填写复核组数或留空处理当前队列，点击「启动」。启动时保存本次图组清单，之后新筛出的轨迹留给下一次复核。Sol 直接读取本地像素和已保存的轨迹，使用 `gpt-6.2-sol` 和 `max` 推理。对保留的候选自动逐帧查询 SkyBoT，查证失败时保存回执和原图，继续任务会重试未完成的查证。

每项任务有自己的启动、暂停、终止和并发设置。进度旁的「组/s」按本次运行新增完成组数和实际运行时间计算，「s/组」为同一吞吐量折算的平均每组用时。继续任务会重新开始测速。单组的实际 FITS 运算耗时可在该组的判读详情中查看。

「暂停」保存台账进度和待处理输入，随后可用「继续」恢复同一批次。「终止」结束当前批次并保留已有记录，之后可启动新的批次。暂停或终止时，面板会显示在途任务的收尾状态。

每组使用固定天区的同夜独立曝光。初筛进度包括零轨迹组和已保存轨迹的组，每个天区只计一次。实际判读完成数单列为 `reviewed`，候选与星历统计随复核更新。历史视觉盲判沿用原始模型和记录。

```powershell
.\panstarrs.cmd campaign blind-10000 --target 10000 --size 320 --downloads 16 --screen-workers 4
.\panstarrs.cmd progress
```

独立复核可用 `panstarrs.cmd review-queue --sol-concurrency 20` 启动，`--limit N` 限制本次图组数。`progress --review` 显示复核任务、待判轨迹及待查证组数。`review-queue --resume` 沿用已保存的清单和逐格回执。

第一条命令在前台运行。`--workers` 控制同时检索和取图的天区数，`--downloads` 控制共享的档案 HTTP 并发上限，可选 1–16，新批次默认 6。同一天区的不同曝光和不同天区均可并行下载，按档案内的原始顺序组装。续跑使用相同的批次名、目标数和裁图尺寸。

`--screen-workers N` 控制本机同时找轨迹的图组数，可设 1–20。新批次默认使用最多 4 个 CPU 进程，受本机逻辑处理器数限制。续跑时，省略此参数或 `--downloads` 会沿用批次上次对应的设置。每个进程一次处理一组完整的 FITS 曝光。不同任务可同时运行，单独开启初筛时只会积累待复核轨迹。

工作台和 `progress` 显示正在筛选的组数及上限（`screen_active` / `screen_slots`）、待筛组数（`screen_waiting`）和本次运行的实际并行峰值（`screen_peak`）。`program_only`、`matrix_groups` 和 `matrix_calls` 分别记录仅经程序筛选的完成组、经 Sol 复核的完成组、已完成的不同矩阵调用。

运行期间可在另一个终端执行 `panstarrs.cmd downloads 12 --campaign blind-2000` 在线调档。上调会放行更多等待中的请求，下调让已经发出的请求正常收尾。进度与各档历史窗口记录下载槽利用率、完成的天区数、HTTP 响应数、成功返回的裁图数、字节数、错误和限流。429 或 503 时各线程共同退避，按服务的 Retry-After 提示等待。不同天区的有效覆盖不同，比较速度时应同时看每秒返回的裁图和每分钟实际完成的图组。

每条轨迹至少有三个独立测量时刻。程序用平滑点源的局部峰值、轮廓、背景强度、固定位置重现率和近似匀速拟合筛选，同一条轨迹占矩阵中的一格。每个时刻生成一张 4×4 原像素图，裁图窗口在各帧保持不动。各格可以来自不同日期，并分别携带 UTC。批次优先提交满 16 格，尾批的空格留黑。Sol 对每格给出运动、疑似或排除结论。红圈使用原始 FITS 测得的中心；疑似轨迹另列出 Sol 能直接支持的帧。每个格子的回执在 SQLite 的 `matrix_votes` 表中持久保存。回复不完整、服务失败或中断时，尚未定案的图组留待续跑。

本版搜索针对可在单帧中提取的点源：峰值阈值为局部散布的 4.1 倍，三次检出的中位值至少 5.5 倍，首末种子位移至少 4 像素。很暗、很慢或明显拖长的天体仍可能漏检。旧批次的回放、逐组对比和实测耗时保存在 `data/validation/`，回放不会增加正式盲搜组数。

后续矩阵复核使用 `gpt-6.2-sol`，每次调用显式指定 `model_reasoning_effort="max"`。矩阵采用 4×4 等宽等高格，候选窗口按 1:1 原始像素写入无损 PNG。不同批次各自保留原始模型、结果和审阅时间。`progress` 和工作台显示最近启动的批次，`progress blind-1000` 可查上一批。SQLite 和 CSV 可按实际模型统计。

**选区依据。** 程序从 J2000 黄道附近选取天区，沿黄经分段推进，再向黄道南北扩展，范围在黄纬 ±10° 内。每个 320 像素裁图约宽 80 角秒。选图使用曝光数、时刻间隔和滤镜一致性。同一序列需要 3–4 次曝光，清单跨度 12–120 分钟。下载后，至少半个裁图面积要在三个时刻都有有效像素。Codex 完成图像判读后，才用星历核查它指出的移动点。[PS1 影像产品说明](https://ps1images.stsci.edu/cgi-bin/ps1cutouts)

**去重口径。** 台账会导入本项目原有图组，包括已释放影像的组。新批次先避开已登记有效图组的视场，以外接圆加一个像素的余量判断重叠。相交天区还会核对曝光文件名、滤镜和拍摄时刻，防止同一曝光经重新分组、改裁图大小或跨 `skycell` 后重复计数。新批次共享这份台账。这里的“新增”指本地项目首次审阅该天区；泛星档案本身也曾被其他巡天团队分析。

### 多批 Sol 并行复核

`review-queue --sol-concurrency N` 控制 Sol 请求数，可设 1–20。省略时优先沿用最近的并发设置，首次默认 2。每满 16 条轨迹且有空槽，就提交一批时间序列矩阵，固定清单的尾批可少于 16 条。手动 `review` 仍支持指定图组，历史一体化批次可显式使用 `campaign --mode combined`。

Sol 使用自己的请求池。下载、找轨迹、Sol 复核和在线查证可同时推进，Sol 子进程按调用关闭本地配置中与看图无关的 stdio MCP 服务。工作台显示本次运行的活跃请求数、上限、待组批轨迹及重试数。矩阵维持原来的等宽等高 4×4、1:1 原始像素和 GPT‑6.2 Sol 的 `max` 推理。

SQLite 的 `sol_batches` 记录格号分配顺序、轨迹、最早候选入队、矩阵就绪、提交与完成的时间。`sol_attempts` 记录各次 CLI 请求的起止时间、可见限流和重试等待。限流时所有尚未发出的请求共享冷却时间，并尊重服务返回的重试提示。完整矩阵的逐格回执与完成状态一起提交。续跑从缺少回执的轨迹补起，源像素和已完成判读按既有保留策略处理。

`sol_benchmark.py` 用相同的一批候选矩阵比较不同的并发设置。运行这个实验需要另行准备本地回放数据，会产生实际模型请求。

### 在哪里看搜索记录

选中右侧候选后，点击“移动分组”即可移至“重点关注”或自定义分组。左侧和观测台账都可按“候选分组”找回对象。一个图组内的不同候选可各自归组。选择“无候选”并确认清理后，工作台会释放对象独有的 FITS 和 PNG。最后一个活动候选移出后，工作台释放整组影像。搜索位置、曝光、测量和星历回执继续保存在原记录中。将对象移回关注分组后，已释放的影像需重新获取。

左侧观测序列只加载有候选记录或有 FITS 轨迹待复核的图组，包括已知天体、回放补充候选和标为伪迹的候选。可按目标类型和本地影像状态筛选。完整搜索记录可在“观测台账”分页查看，选择“无候选记录”即可查询空组。FITS 初筛始终使用完整搜索台账查重，包括已经释放影像的天区和曝光。点击“影像比对”可定位到目标仍保留的测量帧，优先显示 Sol 直接看见目标的曝光。筛选保存在本机浏览器，也可通过当前网址分享。

| 文件 | 记录内容 |
|---|---|
| `data/search-ledger.sqlite3` | 跨批次搜索台账和网格游标。包括天区中心、视场、日期、曝光、预约状态和实际判读记录。`reviewed` 计入完成数，`reserved` 与 `ready` 用于续跑，`unusable` 保留质量排除原因。 |
| `data/campaigns/<批次名>/progress.json` | 运行时间、最近更新、任务状态、已审阅数和候选统计。时间字段采用 UTC。 |
| `data/review-tasks/<复核任务名>/groups.json` 和 `progress.json` | 本次选定的图组、初筛记录 ID、轨迹数，以及 Sol 判读与 SkyBoT 查证进度。 |
| `data/campaigns/<批次名>/searches.csv` | 每 50 个完成组和正常结束时导出一次。每行包括天区、日期、实际曝光和 UTC 中点、模型、候选数、核查状态与匹配对象。在首个检查点之前可直接查看 SQLite。 |
| `data/groups/<图组 ID>/group.json` | 单组原始输入来源、WCS、判读依据、逐帧像素与天球坐标、查询链接和历史结果。 |

工作台显示已入库图组。CSV 适合汇总和筛选，单组证据以 `group.json` 为准；两个 CSV 检查点之间刚完成的图组已经写入 SQLite。为获得包含最新提交的一致备份，可在批次和写入进程退出后复制整个 `data` 目录。

## 让 Codex 搜索指定天区

在此项目的 Codex 聊天中可以直接说「从上次搜索带东侧继续搜三个相邻天区，用 6.2 看图并在线查证候选」。本地命令接口同时支持自动调用 Codex CLI 和当前聊天逐张读图。独立 CLI 调用使用本机 Codex 的登录和模型路由，向所选模型发送这组公开曝光的 PNG。以下例子创建新计划并取回第一组。

```powershell
.\panstarrs.cmd plan east-strip --ra 180.18 --dec -0.32 --rows 1 --cols 3 --start 2014-12-07 --end 2014-12-07
.\panstarrs.cmd next east-strip
.\panstarrs.cmd review GROUP
.\panstarrs.cmd verify GROUP
```

将 `GROUP` 替换为本地图组 ID。多个已下载的图组可用 `panstarrs.cmd review GROUP1 GROUP2 GROUP3 --screen-workers 4` 并行筛选并合并矩阵。重复的图组 ID 只处理一次。中断后重跑相同命令会复用已保存的筛选结果和 Sol 回执。仅有程序提议的窗口会送给 `gpt-6.2-sol`。手动入口可用 `verify` 查证保留的候选，独立复核任务 `review-queue` 会自动查证。

### 自选天区与巡视计划

```powershell
.\panstarrs.cmd discover --ra 180.06474 --dec -0.31564 --start 2014-12-07 --end 2014-12-07
.\panstarrs.cmd fetch --ra 180.06474 --dec -0.31564 --start 2014-12-07 --end 2014-12-07 --size 256 --role control
.\panstarrs.cmd plan my-strip --ra 180.12 --dec -0.32 --rows 2 --cols 3 --start 2014-12-07 --end 2014-12-07 --size 320
.\panstarrs.cmd next my-strip --tiles 3
```

赤经、赤纬使用 ICRS 十进制度。每组从同一 `skycell` 选取同一 UTC 日期的独立单次曝光，默认最多 5 张，跨度最多 3 小时。`--filters g` 可限定单波段。`discover` 给出可传给 `fetch --sequence` 的档案序列 ID；实际下载后会给出包含裁图尺寸的本地图组 ID。下载使用固定裁图中心和尺寸，排除有效像素覆盖少于 5% 的帧，至少三帧有效才入库。局部遮挡仍需看图检查。[STScI 影像服务](https://ps1images.stsci.edu/cgi-bin/ps1cutouts)

网格默认预留约 10% 视场重叠，可用 `--step` 指定角分。`next` 最多下载一组，`--tiles` 限制本次新查询的天区数。坐标、日期筛选、剩余序列、跳过原因和已下载分组保存在 `data/plans`，重启后可继续。同一组重复获取会复用已有文件。

### 在当前 Codex 聊天中直接看图

如果单独的 Codex CLI 没有可用模型路由，可让有看图能力的 GPT-6.2 聊天运行 `packet GROUP`，依次打开返回的原尺寸 PNG。将独立判读按 `review-schema.json` 写入 JSON，再运行以下命令。空候选也应记录判读说明。

```powershell
.\panstarrs.cmd packet GROUP
.\panstarrs.cmd record GROUP review-result.json --model gpt-6.2-sol
.\panstarrs.cmd verify GROUP --candidate C01
```

`record --model` 应填写实际看图的模型名。每个测量点包含 `frame_id`、`x`、`y`。左上角像素中心为 (0, 0)，横轴向右，纵轴向下。模型报告至少三个独立时刻有点源后才可记录一条候选。每帧用各自 FITS 的 WCS 将位置转换成天球坐标；时间根据 FITS 的时间系统和曝光时长计算为 UTC 曝光中点。PNG 只做显示拉伸和上下翻转，FITS 保留测量数据。

### 如何读查证结果

工具按每个测量位置和时刻向 SkyBoT 查询 PS1 台站 F51 的星历，默认半径 60 角秒、位置匹配容差 3 角秒。所有时刻均落在同一对象的容差内，且首末位移与方向相符，才标记已知匹配。右侧可展开单帧原始查询，查看预测坐标与残差。[SkyBoT 接口](https://ssp.imcce.fr/webservices/skybot/api/conesearch/)

`unmatched` 表示本轮有效查询在设定范围内没有找到相符轨迹。`query_error` 表示查询失败，仍须重新查证。可用 `verify GROUP --candidate C01` 单独重查，旧记录会保留。`ambiguous` 或 `inconclusive` 表示需要人工复核。历史星历有轨道误差，单夜视觉判读也可能漏掉暗弱、缓慢移动或被亮星遮挡的点源。评估新天体还需要排除伪迹、取得独立夜晚的测量，再由小行星中心关联或认定。程序不会向 MPC 自动上报。[SkyBoT 误差说明](https://ssp.imcce.fr/webservices/skybot/) · [MPC 发现认定](https://docs.minorplanetcenter.net/mpc-ops-docs/astrometry/discoveries-and-credit/)

### 硬盘用量

本地影像上限为 **50 GB（50,000,000,000 字节）**，覆盖工作台管理的 FITS 和 PNG，包括写盘中的暂存影像。文件数可随影像大小变化。工具在内存中取得整组影像，按实际字节数检查配额和可用磁盘后统一写入；文件数和字节数都可用 `status` 查看。缩略图和红圈在浏览器中复用原 PNG。

程序或 Sol 写入判断后，零候选组释放影像。活动候选尚待查证、未匹配、结果不确定或查证失败时，保留整组已有曝光及掩膜，供检查同夜未检出的位置。已知对象保留测量帧。已确认伪迹的测量依据和星历回执仍在台账中。暂停时尚未定案的输入留到续跑。`prune-reviewed` 将相同规则应用到历史记录，也可完成中断的清理。早先已释放的帧可按逐帧来源用 `restore-evidence` 补回。

```powershell
.\panstarrs.cmd release GROUP
.\panstarrs.cmd status
```

释放后保留坐标、来源、查证和历次判读。可用相同坐标、序列与尺寸重新获取。去重台账在释放后继续保留已审阅记录。
