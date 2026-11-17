param()
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$script = Join-Path $project 'deploy\install_ffmpeg.py'
Push-Location -LiteralPath $project
try {
    python $script
    if ($LASTEXITCODE -ne 0) { throw "ffmpeg 安装失败，退出码 $LASTEXITCODE" }
    $ffmpeg = Join-Path $project 'deploy\bin\ffmpeg\ffmpeg.exe'
    $ffprobe = Join-Path $project 'deploy\bin\ffmpeg\ffprobe.exe'
    if (-not (Test-Path -LiteralPath $ffmpeg) -or -not (Test-Path -LiteralPath $ffprobe)) {
        throw "安装后仍未找到 ffmpeg/ffprobe"
    }
    & $ffmpeg -version | Select-Object -First 1
    Write-Host "ffmpeg 可用：$ffmpeg"
} finally {
    Pop-Location
}
