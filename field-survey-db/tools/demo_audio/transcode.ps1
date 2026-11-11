# 중간 파일(cv2 mp4v 등)을 무음 H.264 mp4 로 바꾼다 - Windows 내장 WinRT MediaTranscoder, ffmpeg 없이.
# 영상 도구의 transcode.ps1(build/demo_video/probe 에서 확인한 방식)과 같은 설정이다 - 무음판과 음성판의 화면이 같도록.
#   powershell -NoProfile -ExecutionPolicy Bypass -File transcode.ps1 -In a.mp4 -Out b.mp4 [-Bitrate 4000000] [-Fps 30] [-NoHardware]
# 마지막 줄: "RESULT status=OK seconds=.. bytes=.."  (실패하면 "ERROR ..." 와 종료 코드 1 또는 2)
param(
    [Parameter(Mandatory = $true)][string]$In,
    [Parameter(Mandatory = $true)][string]$Out,
    [int]$Bitrate = 4000000,
    [int]$Fps = 30,
    [int]$Width = 1920,
    [int]$Height = 1080,
    [switch]$NoHardware
)
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

function Get-Deepest($ex) {
    while ($ex.InnerException) { $ex = $ex.InnerException }
    return $ex
}

try {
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
    $outFull = [System.IO.Path]::GetFullPath($Out)
    $outDir = Split-Path -Parent $outFull
    $outName = Split-Path -Leaf $outFull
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

    $tx = New-Object Windows.Media.Transcoding.MediaTranscoder
    $tx.HardwareAccelerationEnabled = (-not $NoHardware)
    $tx.AlwaysReencode = $true
    $prep = Await-Op ($tx.PrepareFileTranscodeAsync($src, $dst, $profile)) ([Windows.Media.Transcoding.PrepareTranscodeResult])
    if (-not $prep.CanTranscode) {
        Write-Output ("ERROR CannotTranscode: " + $prep.FailureReason)
        exit 2
    }
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Await-ActionProgress ($prep.TranscodeAsync()) ([double])
    $len = (Get-Item -LiteralPath $outFull).Length
    Write-Output ("RESULT status=OK seconds=" + [math]::Round($sw.Elapsed.TotalSeconds, 2).ToString([cultureinfo]::InvariantCulture) + " bytes=$len")
}
catch {
    $e = Get-Deepest $_.Exception
    Write-Output ("ERROR " + $e.GetType().Name + ": " + $e.Message)
    exit 1
}
