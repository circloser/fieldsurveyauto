# Windows 내장 Media Foundation(WinRT MediaTranscoder)으로 H.264 mp4 로 바꾼다 - ffmpeg 없이.
#   powershell -NoProfile -ExecutionPolicy Bypass -File transcode.ps1 -In a.mp4 -Out b.mp4 [-Bitrate 4000000] [-Fps 30] [-Props "guid=값;…"] [-NoHardware]
# (build/demo_video/probe/transcode.ps1 에 인코더 설정 인자 -Props 만 더한 것 - 직접 인코딩(encode.ps1)이 안 될 때의 대체 경로)
param(
    [Parameter(Mandatory = $true)][string]$In,
    [Parameter(Mandatory = $true)][string]$Out,
    [int]$Bitrate = 4000000,
    [int]$Fps = 30,
    [int]$Width = 1920,
    [int]$Height = 1080,
    [string]$Props = "",
    [switch]$NoHardware
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$methods = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 }
$asTaskOp = ($methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$asTaskActProg = ($methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncActionWithProgress`1' })[0]

function Await-Op($op, [Type]$resultType) {
    $task = $asTaskOp.MakeGenericMethod($resultType).Invoke($null, @($op))
    $task.Wait(-1) | Out-Null
    return $task.Result
}
function Await-ActionProgress($op, [Type]$progressType) {
    $task = $asTaskActProg.MakeGenericMethod($progressType).Invoke($null, @($op))
    $task.Wait(-1) | Out-Null
}

[void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
[void][Windows.Storage.StorageFolder, Windows.Storage, ContentType = WindowsRuntime]
[void][Windows.Media.Transcoding.MediaTranscoder, Windows.Media.Transcoding, ContentType = WindowsRuntime]
[void][Windows.Media.MediaProperties.MediaEncodingProfile, Windows.Media.MediaProperties, ContentType = WindowsRuntime]

$inPath = (Resolve-Path -LiteralPath $In).Path
$outDir = Split-Path -Parent ([System.IO.Path]::GetFullPath($Out))
$outName = Split-Path -Leaf $Out
if (-not (Test-Path -LiteralPath $outDir)) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }

$src = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($inPath)) ([Windows.Storage.StorageFile])
$folder = Await-Op ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($outDir)) ([Windows.Storage.StorageFolder])
$dst = Await-Op ($folder.CreateFileAsync($outName, [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])

$profile = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateMp4([Windows.Media.MediaProperties.VideoEncodingQuality]::HD1080p)
$profile.Video.Width = [uint32]$Width
$profile.Video.Height = [uint32]$Height
$profile.Video.Bitrate = [uint32]$Bitrate
$profile.Video.FrameRate.Numerator = [uint32]$Fps
$profile.Video.FrameRate.Denominator = [uint32]1
$profile.Audio = $null
# 인코더 설정(키프레임 간격·품질 기준 등) "guid=값;guid=값" - 출력 형식 속성으로 넣는다.
# (PowerShell 5.1 은 WinRT 맵의 색인을 직접 못 쓰므로 IDictionary 인터페이스로 넣는다)
$idict = [System.Collections.Generic.IDictionary[guid, object]]
foreach ($kv in ($Props -split ';')) {
    $p = $kv -split '='
    if ($p.Count -eq 2) {
        try { $idict.GetProperty('Item').SetValue($profile.Video.Properties, [uint32]$p[1].Trim(), @([guid]$p[0].Trim())) } catch { }
    }
}

$tx = New-Object Windows.Media.Transcoding.MediaTranscoder
$tx.HardwareAccelerationEnabled = (-not $NoHardware)
$tx.AlwaysReencode = $true
$prep = Await-Op ($tx.PrepareFileTranscodeAsync($src, $dst, $profile)) ([Windows.Media.Transcoding.PrepareTranscodeResult])
if (-not $prep.CanTranscode) {
    Write-Output ("CANNOT_TRANSCODE reason=" + $prep.FailureReason)
    exit 2
}
$sw = [System.Diagnostics.Stopwatch]::StartNew()
Await-ActionProgress ($prep.TranscodeAsync()) ([double])
$len = (Get-Item -LiteralPath (Join-Path $outDir $outName)).Length
Write-Output ("OK bytes=$len seconds=" + [math]::Round($sw.Elapsed.TotalSeconds, 1))
