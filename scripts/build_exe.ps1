param(
    [string]$Python = "",
    [switch]$SkipInstall,
    [switch]$SkipModelFetch,
    [switch]$SkipQuickJsFetch
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot

if (-not $Python) {
    $Python = Join-Path $projectRoot ".venv\Scripts\python.exe"
}
if (-not (Test-Path -LiteralPath $Python)) {
    throw "Python 解释器不存在: $Python"
}

$versionLine = Select-String -Path (Join-Path $projectRoot "launcher.py") -Pattern '^VERSION = "([^"]+)"' | Select-Object -First 1
if (-not $versionLine) { throw "无法从 launcher.py 读取 VERSION" }
$version = $versionLine.Matches[0].Groups[1].Value
Write-Host "打包版本: $version" -ForegroundColor Cyan

# 版本元数据同步：从模板（scripts/version_info.txt.template）生成 version_info.txt，
# 版本号取自 launcher.py 的 VERSION，避免 exe 属性页版本号滞后
$versionInfoTemplate = Join-Path $projectRoot "scripts\version_info.txt.template"
$versionInfoPath = Join-Path $projectRoot "scripts\version_info.txt"
$templateText = Get-Content -LiteralPath $versionInfoTemplate -Raw -Encoding UTF8
$cleanVersion = $version -replace '[^0-9.].*$', ''
$versionParts = @(($cleanVersion -split '\.' | ForEach-Object { [int]$_ }) + @(0, 0, 0))[0..3]
$fileVersion = $versionParts -join '.'
$versionInfoText = $templateText `
    -replace '__VERSION_PARTS__', ($versionParts -join ', ') `
    -replace '__VERSION__', $fileVersion
[System.IO.File]::WriteAllText($versionInfoPath, $versionInfoText, [System.Text.Encoding]::UTF8)

if (-not $SkipInstall) {
    & $Python -m pip install --quiet pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "pyinstaller 安装失败" }
}

# 内置句向量模型（bge-small-zh-v1.5，24MB）不入库，打包前拉一次放进 models/。
# 缺了它 semantic.available() 会是 False，对齐静默退回字面相似度，而界面上仍写着
# 「内置」——所以这一步失败必须让构建红掉，不能发出缺模型的包。
if (-not $SkipModelFetch) {
    & $Python (Join-Path $projectRoot "scripts\fetch_embedding_model.py")
    if ($LASTEXITCODE -ne 0) { throw "内置句向量模型下载失败（离线构建可先备好 models\ 再带 -SkipModelFetch）" }
}
& $Python (Join-Path $projectRoot "scripts\fetch_embedding_model.py") --check
if ($LASTEXITCODE -ne 0) { throw "缺少内置句向量模型：models\bge-small-zh-v1.5" }

# 内置轻量 JS 运行时（QuickJS-ng，约 1.8MB）不入库，打包前拉到 bin\qjs.exe。
# 没装 Node.js / Deno 的用户登录 YouTube 后，yt-dlp 会切到 tv_downgraded / web 客户端
# 并依赖 JS 运行时解 EJS 挑战；缺了它会导致登录过风控后仍拿不到格式。
if (-not $SkipQuickJsFetch) {
    & $Python (Join-Path $projectRoot "scripts\fetch_quickjs.py")
    if ($LASTEXITCODE -ne 0) { throw "内置 QuickJS-ng 下载失败（离线构建可先备好 bin\qjs.exe 再带 -SkipQuickJsFetch）" }
}
& $Python (Join-Path $projectRoot "scripts\fetch_quickjs.py") --check
if ($LASTEXITCODE -ne 0) { throw "缺少内置 QuickJS-ng：bin\qjs.exe" }

Set-Location -LiteralPath $projectRoot

# VC++ 运行时的取源目录。PyInstaller 默认收构建机 System32 那一份，而包内 DLL 在搜索顺序上
# 盖过用户自己的 System32 —— 本机 System32 的 base 是 2016 年的 14.00，收进包后 ctranslate2
# 的全局 std::mutex 由旧实现来锁，转写必崩 0xC0000005（取证见 dev-notes/asr-worker-process.md）。
# 所以这里主动挑一份 14.10+ 的 base，用 --add-binary 覆盖（已用实验包验明 --add-binary 赢过
# 自动收集的同名条目）。CI 上没有 conda，会落到 System32，行为与从前一致。
$vcRuntimeCandidates = @()
if ($env:VIDEOTONOTES_VC_RUNTIME_DIR) { $vcRuntimeCandidates += $env:VIDEOTONOTES_VC_RUNTIME_DIR }
$basePrefix = (& $Python -c "import sys; print(sys.base_prefix)").Trim()
$vcRuntimeCandidates += (Join-Path $basePrefix "Library\bin")
$vcRuntimeCandidates += $basePrefix
$vcRuntimeCandidates += (Join-Path $env:SystemRoot "System32")

$vcRuntimeDir = $null
foreach ($dir in $vcRuntimeCandidates) {
    if (-not $dir -or -not (Test-Path -LiteralPath $dir)) { continue }
    $baseDll = Join-Path $dir "msvcp140.dll"
    $crtDll = Join-Path $dir "vcruntime140.dll"
    if (-not (Test-Path -LiteralPath $baseDll)) { continue }
    if (-not (Test-Path -LiteralPath $crtDll)) { continue }
    $vcVersion = (Get-Item -LiteralPath $baseDll).VersionInfo.FileVersion
    if ($vcVersion -notmatch '^(\d+)\.(\d+)') { continue }
    if ([int]$Matches[1] -gt 14 -or ([int]$Matches[1] -eq 14 -and [int]$Matches[2] -ge 10)) {
        $vcRuntimeDir = $dir
        Write-Host ("包内 C++ 运行时取自 {0}（msvcp140.dll {1}）" -f $dir, $vcVersion) -ForegroundColor Cyan
        break
    }
    Write-Host ("  跳过 {0}：msvcp140.dll {1} 低于 14.10" -f $dir, $vcVersion) -ForegroundColor DarkGray
}
if (-not $vcRuntimeDir) {
    throw ("候选目录里没有 14.10+ 的 msvcp140.dll / vcruntime140.dll（查过：" +
           ($vcRuntimeCandidates -join "、") +
           "）。装一份 VC++ 2015-2022 可再发行组件，或用 VIDEOTONOTES_VC_RUNTIME_DIR 指个目录。")
}

# 取源目录里存在的这几个全用 --add-binary 钉死，让包内是同一代运行时——实验包就是这么打的，
# 产物与验过的字节保持一致才作数（缺的文件不传，PyInstaller 对不存在的源会直接报错）。
$vcAdd = @()
foreach ($dllName in @("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
                       "vcruntime140.dll", "vcruntime140_1.dll")) {
    $source = Join-Path $vcRuntimeDir $dllName
    if (Test-Path -LiteralPath $source) {
        $vcAdd += "--add-binary"
        $vcAdd += "$source;."
    } else {
        Write-Host ("  {0} 在取源目录里没有，按 PyInstaller 自动收集" -f $dllName) -ForegroundColor DarkGray
    }
}

# 整条命令行拼成数组再 splat：PyInstaller 的 --add-binary 条数取决于该目录里有哪些伴生 DLL，
# 循环拼数组比反引号续行少一个坑（续行漏一个反引号就整行掉参数）。
# 用 `+=` 而不是把 $vcAdd 塞进数组字面量：字面量里的数组会成为嵌套元素，只有 splat 时才摊平，
# 中间任何一步想数元素个数都会数错。
$pyiArgs = @(
    "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--noconsole",
    "--name", "VideoToNo",
    "--add-data", "frontend;frontend",
    "--add-data", "sources/icon.png;sources",
    "--add-data", "sources/icon.ico;sources"
)
$pyiArgs += $vcAdd
$pyiArgs += @(
    "--collect-data", "faster_whisper",
    "--collect-data", "yt_dlp_ejs",
    "--collect-data", "docx",
    "--collect-all", "sherpa_onnx",
    # 句向量语义对齐：onnxruntime 的 DLL/capi 与 tokenizers 的 Rust 扩展都要整包收，
    # 模型目录由 scripts\fetch_embedding_model.py 准备（semantic.py 在 _MEI/models 下找它）
    "--collect-all", "onnxruntime",
    "--collect-all", "tokenizers",
    # latex2mathml 运行时读包内的 unimathsymbols.txt（os.path.realpath(__file__) 定位）
    "--collect-data", "latex2mathml",
    "--add-data", "models/bge-small-zh-v1.5;models/bge-small-zh-v1.5",
    "--add-binary", "bin/qjs.exe;bin",
    "--collect-submodules", "mcp.server",
    "--collect-data", "mcp",
    "--version-file", "scripts\version_info.txt",
    "--icon", "sources\icon.ico",
    "--hidden-import", "pystray._win32",
    "--exclude-module", "tkinter",
    "launcher.py"
)
& $Python @pyiArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败" }

$exePath = Join-Path $projectRoot "dist\VideoToNo.exe"
if (-not (Test-Path -LiteralPath $exePath)) { throw "未找到 PyInstaller 产物: $exePath" }

# 收尾再量一次产物里的 VC++ 运行时版本，作为上面取源的兜底：包内 DLL 在搜索顺序上盖过用户
# 自己的 System32，一份 2016 年的 base 会让每个用户的转写都崩 0xC0000005（2026-10 群测，
# 崩点 msvcp140!mtx_do_lock，取证见 dev-notes/asr-worker-process.md）。
# 门槛定 14.10：msvcp140_1.dll 这个组件从 VS2017 15.3 才有，base 比 _1 老一整条产品线是
# 不被支持的组合。宁可构建红叉，也不要发一个"用户一点就静默消失、日志一行不剩"的包。
$runtimeDir = Join-Path $projectRoot ".tmp\bundle-runtimes"
& $Python (Join-Path $projectRoot "scripts\extract_bundle_runtimes.py") $exePath --out $runtimeDir
if ($LASTEXITCODE -ne 0) { throw "抽不出包内运行时，无法判断版本（PyInstaller 可能没收到）" }
foreach ($dllName in @("msvcp140.dll", "vcruntime140.dll")) {
    $dllPath = Join-Path $runtimeDir $dllName
    if (-not (Test-Path -LiteralPath $dllPath)) { throw "包里没有 $dllName" }
    $dllVersion = (Get-Item -LiteralPath $dllPath).VersionInfo.FileVersion
    if ($dllVersion -notmatch '^(\d+)\.(\d+)') { throw "$dllName 版本号读不出来：$dllVersion" }
    Write-Host ("  包内运行时 {0} -> {1}" -f $dllName, $dllVersion)
    if ([int]$Matches[1] -lt 14 -or ([int]$Matches[1] -eq 14 -and [int]$Matches[2] -lt 10)) {
        throw ("包内 $dllName 是 $dllVersion，低于 14.10（取源目录 $vcRuntimeDir 没生效）。" +
               "这个包会在转写时崩掉用户的任务：先查上面的取源日志，必要时用 " +
               "VIDEOTONOTES_VC_RUNTIME_DIR 指一份 14.10+ 的运行时再重打。")
    }
}

# 打包发布用便携压缩包：外层 zip 带版本号（避免下载目录撞名），内部为固定名 VideoToNo.exe
# （桌面快捷方式、Skill 记住路径与应用内原地自更新均长期稳定不断链）。
$zipPath = Join-Path $projectRoot "dist\VideoToNo-$version-windows-x64.zip"
$zipOut = & $Python (Join-Path $projectRoot "scripts\pack_release_zip.py") $exePath $zipPath
if ($LASTEXITCODE -ne 0) { throw "便携压缩包打包失败: $zipPath" }
$zipSha256 = ([string]($zipOut | Select-Object -Last 1)).Trim()

Write-Host ""
Write-Host "构建完成（便携可执行文件）: $exePath" -ForegroundColor Cyan
Write-Host "发布压缩包（含固定名 VideoToNo.exe）: $zipPath" -ForegroundColor Green
Write-Host "exe 大小: $([math]::Round((Get-Item -LiteralPath $exePath).Length / 1MB, 1)) MB"
Write-Host "zip 大小: $([math]::Round((Get-Item -LiteralPath $zipPath).Length / 1MB, 1)) MB"
Write-Host "zip SHA-256: $zipSha256"
