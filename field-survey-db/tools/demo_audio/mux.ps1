# 영상(중간 파일)에 음성 트랙(wav)을 얹어 H.264 + AAC mp4 로 만든다 - Windows 내장 WinRT MediaComposition, ffmpeg 없이.
#   powershell -NoProfile -ExecutionPolicy Bypass -File mux.ps1 -Video v.mp4 -Audio a.wav -Out out.mp4 [-Bitrate 4000000] [-AudioBitrate 160000] [-Fps 30] [-Fast]
# 마지막 줄: "RESULT status=None seconds=.. bytes=.. video_s=.. audio_s=.."  (실패하면 "ERROR ..." 와 종료 코드 1 또는 2)
# 영상을 다시 인코딩한다(느리다). 보통은 tools/demo_audio/mux.py 의 remux 방식(transcode.ps1 + audio.ps1 + 파이썬)을 쓴다.
param(
    [Parameter(Mandatory = $true)][string]$Video,
    [Parameter(Mandatory = $true)][string]$Audio,
    [Parameter(Mandatory = $true)][string]$Out,
    [int]$Bitrate = 4000000,
    [int]$AudioBitrate = 160000,
    [int]$Fps = 30,
    [int]$Width = 1920,
    [int]$Height = 1080,
    [int]$AudioChannels = 2,
    [switch]$Fast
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
    $asTaskOpProg = ($methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperationWithProgress`2' })[0]

    function Await-Op($op, [Type]$resultType) {
        $task = $asTaskOp.MakeGenericMethod($resultType).Invoke($null, @($op))
        $task.Wait(-1) | Out-Null
        return $task.Result
    }
    function Await-OpProgress($op, [Type]$resultType, [Type]$progressType) {
        $task = $asTaskOpProg.MakeGenericMethod($resultType, $progressType).Invoke($null, @($op))
        $task.Wait(-1) | Out-Null
        return $task.Result
    }
    # PowerShell 5.1 은 WinRT 목록(IVector<T>)을 형식 없는 COM 개체로 보여 주므로 ICollection<T>.Add 를 리플렉션으로 부른다
    function Add-ToWinRtList($list, [Type]$itemType, $item) {
        $iface = [System.Collections.Generic.ICollection`1].MakeGenericType($itemType)
        [void]$iface.GetMethod('Add').Invoke($list, @($item))
    }

    [void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
    [void][Windows.Storage.StorageFolder, Windows.Storage, ContentType = WindowsRuntime]
    [void][Windows.Media.Editing.MediaComposition, Windows.Media.Editing, ContentType = WindowsRuntime]
    [void][Windows.Media.Editing.MediaClip, Windows.Media.Editing, ContentType = WindowsRuntime]
    [void][Windows.Media.Editing.BackgroundAudioTrack, Windows.Media.Editing, ContentType = WindowsRuntime]
    [void][Windows.Media.MediaProperties.MediaEncodingProfile, Windows.Media.MediaProperties, ContentType = WindowsRuntime]
    [void][Windows.Media.MediaProperties.AudioEncodingProperties, Windows.Media.MediaProperties, ContentType = WindowsRuntime]
    [void][Windows.Media.Transcoding.TranscodeFailureReason, Windows.Media.Transcoding, ContentType = WindowsRuntime]

    $videoPath = (Resolve-Path -LiteralPath $Video).Path
    $audioPath = (Resolve-Path -LiteralPath $Audio).Path
    $outFull = [System.IO.Path]::GetFullPath($Out)
    $outDir = Split-Path -Parent $outFull
    $outName = Split-Path -Leaf $outFull
    if (-not (Test-Path -LiteralPath $outDir)) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }

    $vFile = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($videoPath)) ([Windows.Storage.StorageFile])
    $aFile = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($audioPath)) ([Windows.Storage.StorageFile])
    $folder = Await-Op ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($outDir)) ([Windows.Storage.StorageFolder])
    $dst = Await-Op ($folder.CreateFileAsync($outName, [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])

    $clip = Await-Op ([Windows.Media.Editing.MediaClip]::CreateFromFileAsync($vFile)) ([Windows.Media.Editing.MediaClip])
    $comp = New-Object Windows.Media.Editing.MediaComposition
    Add-ToWinRtList $comp.Clips ([Windows.Media.Editing.MediaClip]) $clip
    $bg = Await-Op ([Windows.Media.Editing.BackgroundAudioTrack]::CreateFromFileAsync($aFile)) ([Windows.Media.Editing.BackgroundAudioTrack])
    Add-ToWinRtList $comp.BackgroundAudioTracks ([Windows.Media.Editing.BackgroundAudioTrack]) $bg

    $profile = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateMp4([Windows.Media.MediaProperties.VideoEncodingQuality]::HD1080p)
    $profile.Video.Width = [uint32]$Width
    $profile.Video.Height = [uint32]$Height
    $profile.Video.Bitrate = [uint32]$Bitrate
    $profile.Video.FrameRate.Numerator = [uint32]$Fps
    $profile.Video.FrameRate.Denominator = [uint32]1
    $profile.Audio = [Windows.Media.MediaProperties.AudioEncodingProperties]::CreateAac([uint32]48000, [uint32]$AudioChannels, [uint32]$AudioBitrate)

    $trim = [Windows.Media.Editing.MediaTrimmingPreference]::Precise
    if ($Fast) { $trim = [Windows.Media.Editing.MediaTrimmingPreference]::Fast }
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $res = Await-OpProgress ($comp.RenderToFileAsync($dst, $trim, $profile)) ([Windows.Media.Transcoding.TranscodeFailureReason]) ([double])
    $len = (Get-Item -LiteralPath $outFull).Length
    Write-Output ("RESULT status=$res seconds=" + [math]::Round($sw.Elapsed.TotalSeconds, 2).ToString([cultureinfo]::InvariantCulture) + " bytes=$len video_s=" + $clip.OriginalDuration.TotalSeconds.ToString([cultureinfo]::InvariantCulture) + " audio_s=" + $bg.OriginalDuration.TotalSeconds.ToString([cultureinfo]::InvariantCulture))
    if ("$res" -ne "None") { exit 2 }
}
catch {
    $e = Get-Deepest $_.Exception
    Write-Output ("ERROR " + $e.GetType().Name + ": " + $e.Message)
    exit 1
}
