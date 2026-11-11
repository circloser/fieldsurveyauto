# Windows 내장 인코더(Media Foundation, WinRT MediaTranscoder)로 H.264 mp4 를 바로 만든다 - ffmpeg 도 중간 파일도 없이.
#   powershell -NoProfile -ExecutionPolicy Bypass -File encode.ps1 -Out b.mp4 -Pipe dv_enc_1234 [-Bitrate 2500000] [-Fps 30]
#     [-Width 1920] [-Height 1080] [-H264Profile 100] [-Props "guid=값;guid=값"] [-NoHardware]
# 이름 있는 파이프(\\.\pipe\<Pipe>)를 열고 'READY' 를 찍은 뒤, 그 파이프로 들어오는 NV12 원본 프레임(프레임마다
# Width*Height*1.5 바이트, BT.709 제한 범위)을 차례로 인코딩한다. 보내는 쪽이 파이프를 닫으면 끝난다.
# 끝나면 'OK frames=<n> bytes=<크기> seconds=<초>' 를, 못 하면 'FAIL ...' 을 찍는다.
param(
    [Parameter(Mandatory = $true)][string]$Out,
    [Parameter(Mandatory = $true)][string]$Pipe,
    [int]$Bitrate = 2500000,
    [int]$Fps = 30,
    [int]$Width = 1920,
    [int]$Height = 1080,
    [int]$H264Profile = 0,
    [string]$Props = "",
    [switch]$NoHardware
)
$ErrorActionPreference = 'Stop'

$code = @'
using System;
using System.IO;
using System.IO.Pipes;
using System.Threading;
using System.Threading.Tasks;
using Windows.Foundation;
using Windows.Media.Core;
using Windows.Media.MediaProperties;
using Windows.Media.Transcoding;
using Windows.Storage;
using Windows.Storage.Streams;

public static class DvEncoder
{
    static readonly Guid MF_MT_YUV_MATRIX = new Guid("3E23D450-2C75-4D25-A00E-B91670D12327");
    static readonly Guid MF_MT_VIDEO_NOMINAL_RANGE = new Guid("C21B8EE5-B956-4071-8DAF-325EDF5CAB11");
    static readonly Guid MF_MT_VIDEO_PRIMARIES = new Guid("DBFBE4D7-0740-4EE0-8192-850AB0E21935");
    static readonly Guid MF_MT_TRANSFER_FUNCTION = new Guid("5FB0FCE9-BE5C-4935-A811-EC838F8EED93");

    // BT.709, 16..235 (tags only - the caller already sends BT.709 limited-range NV12)
    static void Bt709(VideoEncodingProperties p)
    {
        try
        {
            p.Properties[MF_MT_YUV_MATRIX] = (uint)1;
            p.Properties[MF_MT_VIDEO_NOMINAL_RANGE] = (uint)2;
            p.Properties[MF_MT_VIDEO_PRIMARIES] = (uint)2;
            p.Properties[MF_MT_TRANSFER_FUNCTION] = (uint)5;
        }
        catch (Exception) { }
    }

    // WinRT async without System.Runtime.WindowsRuntime helpers (they need the SDK union metadata to compile)
    static T Wait<T>(IAsyncOperation<T> op)
    {
        while (op.Status == AsyncStatus.Started) Thread.Sleep(2);
        if (op.Status == AsyncStatus.Error) throw op.ErrorCode;
        if (op.Status == AsyncStatus.Canceled) throw new OperationCanceledException();
        return op.GetResults();
    }

    static void Wait<P>(IAsyncActionWithProgress<P> op)
    {
        while (op.Status == AsyncStatus.Started) Thread.Sleep(5);
        if (op.Status == AsyncStatus.Error) throw op.ErrorCode;
        if (op.Status == AsyncStatus.Canceled) throw new OperationCanceledException();
        op.GetResults();
    }

    public static int H264Profile = 0;      // 0 = encoder default, 77 = Main, 100 = High
    public static string Props = "";        // extra output-type attributes: "guid=uint;guid=uint"

    public static string Run(string outPath, string pipeName, int width, int height, int fps, uint bitrate, bool hardware)
    {
        try { return Task.Run(() => Encode(outPath, pipeName, width, height, fps, bitrate, hardware)).Result; }
        catch (AggregateException e) { Exception x = e.Flatten().InnerException; return "FAIL " + x.GetType().Name + ": " + x.Message; }
        catch (Exception e) { return "FAIL " + e.GetType().Name + ": " + e.Message; }
    }

    static string Encode(string outPath, string pipeName, int width, int height, int fps, uint bitrate, bool hardware)
    {
        int frameSize = width * height * 3 / 2;
        long count = 0;
        string readError = null;
        using (var pipe = new NamedPipeServerStream(pipeName, PipeDirection.In, 1, PipeTransmissionMode.Byte, PipeOptions.None, 16 << 20, 0))
        {
            Console.Out.WriteLine("READY");
            Console.Out.Flush();
            pipe.WaitForConnection();

            var input = VideoEncodingProperties.CreateUncompressed(MediaEncodingSubtypes.Nv12, (uint)width, (uint)height);
            input.FrameRate.Numerator = (uint)fps;
            input.FrameRate.Denominator = 1;
            input.PixelAspectRatio.Numerator = 1;
            input.PixelAspectRatio.Denominator = 1;
            Bt709(input);
            var source = new MediaStreamSource(new VideoStreamDescriptor(input));
            source.CanSeek = false;
            source.BufferTime = TimeSpan.Zero;
            source.Starting += (s, e) => { e.Request.SetActualStartPosition(TimeSpan.Zero); };
            byte[] buf = new byte[frameSize];
            source.SampleRequested += (s, e) =>
            {
                try
                {
                    int got = 0;
                    while (got < frameSize)
                    {
                        int r = pipe.Read(buf, got, frameSize - got);
                        if (r <= 0) break;
                        got += r;
                    }
                    if (got < frameSize) return;          // sender closed the pipe: end of stream (leave Sample unset)
                    var dw = new DataWriter();
                    dw.WriteBytes(buf);
                    IBuffer ib = dw.DetachBuffer();
                    var sample = MediaStreamSample.CreateFromBuffer(ib, TimeSpan.FromTicks(count * 10000000L / fps));
                    sample.Duration = TimeSpan.FromTicks((count + 1) * 10000000L / fps - count * 10000000L / fps);
                    sample.KeyFrame = true;
                    e.Request.Sample = sample;
                    count++;
                }
                catch (Exception ex) { readError = ex.GetType().Name + ": " + ex.Message; }
            };

            var profile = MediaEncodingProfile.CreateMp4(VideoEncodingQuality.HD1080p);
            profile.Audio = null;
            profile.Video.Width = (uint)width;
            profile.Video.Height = (uint)height;
            profile.Video.Bitrate = bitrate;
            profile.Video.FrameRate.Numerator = (uint)fps;
            profile.Video.FrameRate.Denominator = 1;
            profile.Video.PixelAspectRatio.Numerator = 1;
            profile.Video.PixelAspectRatio.Denominator = 1;
            Bt709(profile.Video);
            if (H264Profile > 0) profile.Video.ProfileId = H264Profile;
            foreach (string kv in Props.Split(new char[] { ';' }, StringSplitOptions.RemoveEmptyEntries))
            {
                string[] p = kv.Split('=');
                if (p.Length == 2) profile.Video.Properties[new Guid(p[0].Trim())] = uint.Parse(p[1].Trim());
            }

            string full = Path.GetFullPath(outPath);
            StorageFolder folder = Wait(StorageFolder.GetFolderFromPathAsync(Path.GetDirectoryName(full)));
            StorageFile file = Wait(folder.CreateFileAsync(Path.GetFileName(full), CreationCollisionOption.ReplaceExisting));
            var sw = System.Diagnostics.Stopwatch.StartNew();
            IRandomAccessStream dst = Wait(file.OpenAsync(FileAccessMode.ReadWrite));
            try
            {
                var tx = new MediaTranscoder();
                tx.HardwareAccelerationEnabled = hardware;
                tx.AlwaysReencode = true;
                PrepareTranscodeResult prep = Wait(tx.PrepareMediaStreamSourceTranscodeAsync(source, dst, profile));
                if (!prep.CanTranscode) return "FAIL cannot transcode: " + prep.FailureReason;
                Wait(prep.TranscodeAsync());
            }
            finally
            {
                IDisposable d = dst as IDisposable;
                if (d != null) d.Dispose();
            }
            if (readError != null) return "FAIL read: " + readError;
            long bytes = new FileInfo(full).Length;
            return "OK frames=" + count + " bytes=" + bytes + " seconds=" + sw.Elapsed.TotalSeconds.ToString("0.0");
        }
    }
}
'@

$fw = [System.Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()
$md = Join-Path $env:WINDIR 'System32\WinMetadata'
$refs = @(
    (Join-Path $md 'Windows.Foundation.winmd'),
    (Join-Path $md 'Windows.Media.winmd'),
    (Join-Path $md 'Windows.Storage.winmd'),
    (Join-Path $fw 'System.Runtime.dll'),
    (Join-Path $fw 'System.Runtime.InteropServices.WindowsRuntime.dll'),
    (Join-Path $fw 'System.Threading.Tasks.dll'),
    (Join-Path $fw 'System.IO.dll'),
    'System.dll',
    'System.Core.dll'
) | Where-Object { ($_ -notmatch '\\') -or (Test-Path -LiteralPath $_) }

try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    # .winmd 는 어셈블리로 불러올 수 없으므로(-ReferencedAssemblies 는 불러 보려다 실패한다) 컴파일러 참조로만 넘긴다.
    $cp = New-Object System.CodeDom.Compiler.CompilerParameters
    $cp.ReferencedAssemblies.AddRange([string[]]$refs)
    $cp.GenerateInMemory = $true
    $cp.CompilerOptions = '/optimize+ /nowarn:1701,1702'
    Add-Type -TypeDefinition $code -CompilerParameters $cp
}
catch {
    Write-Output ("FAIL compile: " + $_.Exception.Message)
    foreach ($e in $_.Exception.LoaderExceptions) { Write-Output ("  " + $e.Message) }
    foreach ($e in $Error) { if ($e.FullyQualifiedErrorId -like 'SOURCE_CODE_ERROR*') { Write-Output ("  " + $e.ToString()) } }
    exit 3
}
$outDir = Split-Path -Parent ([System.IO.Path]::GetFullPath($Out))
if (-not (Test-Path -LiteralPath $outDir)) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }
[DvEncoder]::H264Profile = $H264Profile
[DvEncoder]::Props = $Props
$r = [DvEncoder]::Run([System.IO.Path]::GetFullPath($Out), $Pipe, $Width, $Height, $Fps, [uint32]$Bitrate, (-not $NoHardware))
Write-Output $r
if ($r -like 'OK*') { exit 0 } else { exit 2 }
