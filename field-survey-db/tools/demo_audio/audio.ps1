# 음성만 변환한다 - Windows 내장 WinRT MediaTranscoder, ffmpeg 없이.
#   -Format aac : WAV -> AAC(.m4a)  (영상에 얹을 음성 트랙 인코딩)
#   -Format wav : mp4/m4a 의 음성 -> 16bit PCM WAV  (검증용으로 음성만 뽑기)
#   powershell -NoProfile -ExecutionPolicy Bypass -File audio.ps1 -In a.wav -Out a.m4a -Format aac [-Bitrate 160000] [-Channels 2] [-SampleRate 48000]
# 마지막 줄: "RESULT status=OK seconds=.. bytes=.."  (실패하면 "ERROR ..." 와 종료 코드 1 또는 2)
param(
    [Parameter(Mandatory = $true)][string]$In,
    [Parameter(Mandatory = $true)][string]$Out,
    [Parameter(Mandatory = $true)][ValidateSet('aac', 'wav')][string]$Format,
    [int]$Bitrate = 160000,
    [int]$Channels = 2,
    [int]$SampleRate = 48000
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
    [void][Windows.Media.MediaProperties.AudioEncodingProperties, Windows.Media.MediaProperties, ContentType = WindowsRuntime]

    $inPath = (Resolve-Path -LiteralPath $In).Path
    $outFull = [System.IO.Path]::GetFullPath($Out)
    $outDir = Split-Path -Parent $outFull
    $outName = Split-Path -Leaf $outFull
    if (-not (Test-Path -LiteralPath $outDir)) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }

    $src = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($inPath)) ([Windows.Storage.StorageFile])
    $folder = Await-Op ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($outDir)) ([Windows.Storage.StorageFolder])
    $dst = Await-Op ($folder.CreateFileAsync($outName, [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])

    # 음성 속성은 Create* 로 통째로 만든다(낱개로 고치면 비트레이트가 안 맞아 "CannotTranscode Unknown" 이 난다)
    $q = [Windows.Media.MediaProperties.AudioEncodingQuality]::High
    if ($Format -eq 'aac') {
        $profile = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateM4a($q)
        $profile.Audio = [Windows.Media.MediaProperties.AudioEncodingProperties]::CreateAac([uint32]$SampleRate, [uint32]$Channels, [uint32]$Bitrate)
    }
    else {
        $profile = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateWav($q)
        $profile.Audio = [Windows.Media.MediaProperties.AudioEncodingProperties]::CreatePcm([uint32]$SampleRate, [uint32]$Channels, [uint32]16)
    }
    $profile.Video = $null

    $tx = New-Object Windows.Media.Transcoding.MediaTranscoder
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
