# 打开候选轨链图集

[直接进入交互版](https://delphinium1987.github.io/FroggyandCatty-Find_A_Star/candidate-atlas/)

## 直接查阅

- **GitHub 中**　点击 [总目录](./catalog.md)，再点组号即可查看测点变更、判定依据和轨道参数。
- **电脑上**　下载项目 ZIP，完整解压后进入 `docs/candidate-atlas/`，双击 `index.html`。启动时会自动读取同目录的索引，打开证据时再读取对应分册，不需要命令行、安装依赖或建立 Git 关联。
- **原始影像和更新助手**　从[档案预发布](https://github.com/Delphinium1987/FroggyandCatty-Find_A_Star/releases/tag/atlas-20261213)下载 `F51-archive-20261213.zip`。完整解压后双击其中的 `index.html`，可访问原始 FITS。Windows 上使用配套查询助手才能向 MPC 发起新查询。公开归属不能单独判定关联申请被拒收。
- **已部署的网站**　打开网站地址即可。GitHub 的文件浏览页会展示 HTML 源码，只有托管后的网页地址才会直接运行交互界面。

## 浏览

点击列表中的候选，查看观测、逐夜核查、轨道、影像和结论。输入原组号、轨链 ID、短轨或观测日期可定位，已合并的旧组号仍可搜索。黄色为提交前风险，红色为提交时已有代号。时间和结果以页面标明的快照为准。

轨道显示默认实时运行。选择“20 秒 / 圈”可观察近日点和远日点的速度变化。动画按当前选定的归档根数演示，忽略其他天体摄动。

影像卡片右上角可以显示或隐藏已有测量标记。点开图片可以放大。部分历史合成图仍保留原始标注。点击“包内”链接可复制对应文件在完整离线包内的相对路径。

## 文件组织

`index.html` 是入口，`atlas.js` 是交互界面。`catalog-data.js` 保存 578 个主条目的索引，`status.js` 保存核对快照，`inventory.js` 记录 9,810 个资料文件的位置。`packs.js` 根据需要读取 `part-01.js` 至 `part-34.js` 并解压所选文件。请保持这些文件在同一目录，不要改变分册名称。使用支持 DecompressionStream 的现代浏览器。网页没有内置登录凭据，不会把数据上传至外部预览服务。

## 可选的联网预览和发布

在有权限的 [GitHub Codespaces](https://codespaces.new/Delphinium1987/FroggyandCatty-Find_A_Star?ref=main) 中可以运行 `python3 docs/candidate-atlas/serve.py`，在端口面板打开 8766，保持端口为 Private。使用 Codespaces 会消耗个人或组织的配额。这一步只用于远程交互预览。

如需重新部署 GitHub Pages，在仓库 Settings → Pages 中选择 Deploy from a branch、`main` 和 `/docs`，保存并等待首次部署。默认项目地址为 `https://delphinium1987.github.io/FroggyandCatty-Find_A_Star/candidate-atlas/`。该发布方式会托管整个 docs 目录。也可以单独将本目录原样放到 HTTPS 静态站点。
