// AimLog 桌面声音采集器：WASAPI loopback -> 16-bit PCM WAV（供 FFmpeg 裁片混流）
// 仅使用 Windows 自带的 .NET Framework 4 / COM，不需要第三方库。
// 编译：桌面端/工具/构建桌面声音采集工具.py（调用系统 csc.exe /platform:x64）
using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace AimLogAudio
{
    internal enum EDataFlow { eRender = 0, eCapture = 1, eAll = 2 }
    internal enum ERole { eConsole = 0, eMultimedia = 1, eCommunications = 2 }

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    internal class MMDeviceEnumeratorComObject { }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDeviceEnumerator
    {
        [PreserveSig] int EnumAudioEndpoints(EDataFlow dataFlow, int dwStateMask, out IntPtr ppDevices);
        [PreserveSig] int GetDefaultAudioEndpoint(EDataFlow dataFlow, ERole role, out IMMDevice ppEndpoint);
        [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string pwstrId, out IMMDevice ppDevice);
        [PreserveSig] int RegisterEndpointNotificationCallback(IntPtr pClient);
        [PreserveSig] int UnregisterEndpointNotificationCallback(IntPtr pClient);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDevice
    {
        [PreserveSig] int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams,
            [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
        [PreserveSig] int OpenPropertyStore(int stgmAccess, out IntPtr ppProperties);
        [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string ppstrId);
        [PreserveSig] int GetState(out int pdwState);
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioClient
    {
        [PreserveSig] int Initialize(int shareMode, int streamFlags, long hnsBufferDuration, long hnsPeriodicity,
            IntPtr pFormat, IntPtr audioSessionGuid);
        [PreserveSig] int GetBufferSize(out uint pNumBufferFrames);
        [PreserveSig] int GetStreamLatency(out long phnsLatency);
        [PreserveSig] int GetCurrentPadding(out uint pNumPaddingFrames);
        [PreserveSig] int IsFormatSupported(int shareMode, IntPtr pFormat, out IntPtr ppClosestMatch);
        [PreserveSig] int GetMixFormat(out IntPtr ppDeviceFormat);
        [PreserveSig] int GetDevicePeriod(out long pDefaultDevicePeriod, out long pMinimumDevicePeriod);
        [PreserveSig] int Start();
        [PreserveSig] int Stop();
        [PreserveSig] int Reset();
        [PreserveSig] int SetEventHandle(IntPtr eventHandle);
        [PreserveSig] int GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioCaptureClient
    {
        [PreserveSig] int GetBuffer(out IntPtr ppData, out uint pNumFramesToRead, out uint pdwFlags,
            out ulong pu64DevicePosition, out ulong pu64QPCPosition);
        [PreserveSig] int ReleaseBuffer(uint numFramesRead);
        [PreserveSig] int GetNextPacketSize(out uint pNumFramesInNextPacket);
    }

    [ComImport, Guid("41D949AB-9862-444A-80F6-C261334DA5EB"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IActivateAudioInterfaceCompletionHandler
    {
        [PreserveSig] int ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation);
    }

    [ComImport, Guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAgileObject
    {
    }

    [ComImport, Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IActivateAudioInterfaceAsyncOperation
    {
        [PreserveSig] int GetActivateResult(out int activateResult,
            [MarshalAs(UnmanagedType.IUnknown)] out object activatedInterface);
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct AudioClientProcessLoopbackParams
    {
        public uint TargetProcessId;
        public int ProcessLoopbackMode; // 0 = include target process tree
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct AudioClientActivationParams
    {
        public int ActivationType; // 1 = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
        public AudioClientProcessLoopbackParams ProcessLoopbackParams;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct BlobData
    {
        public uint CbSize;
        public IntPtr PBlobData;
    }

    [StructLayout(LayoutKind.Explicit)]
    internal struct PropVariantBlob
    {
        [FieldOffset(0)] public ushort Vt;
        [FieldOffset(2)] public ushort WReserved1;
        [FieldOffset(4)] public ushort WReserved2;
        [FieldOffset(6)] public ushort WReserved3;
        [FieldOffset(8)] public BlobData Blob;

        public static PropVariantBlob FromBlob(IntPtr data, uint size)
        {
            PropVariantBlob pv = new PropVariantBlob();
            pv.Vt = 65; // VT_BLOB
            pv.Blob.CbSize = size;
            pv.Blob.PBlobData = data;
            return pv;
        }
    }

    [ComVisible(true), ClassInterface(ClassInterfaceType.None)]
    internal sealed class AudioActivationHandler : IActivateAudioInterfaceCompletionHandler, IAgileObject, IDisposable
    {
        private readonly ManualResetEventSlim done = new ManualResetEventSlim(false);
        public IAudioClient Client;
        public string ErrorText;

        public int ActivateCompleted(IActivateAudioInterfaceAsyncOperation operation)
        {
            try
            {
                int activateResult;
                object activatedInterface;
                int hr = operation.GetActivateResult(out activateResult, out activatedInterface);
                if (hr < 0) Marshal.ThrowExceptionForHR(hr);
                if (activateResult < 0) Marshal.ThrowExceptionForHR(activateResult);
                Client = activatedInterface as IAudioClient;
                if (Client == null) throw new InvalidCastException("ActivateAudioInterfaceAsync did not return IAudioClient");
            }
            catch (Exception ex)
            {
                ErrorText = ex.Message;
            }
            finally
            {
                try { done.Set(); } catch { }
            }
            return 0;
        }

        public bool Wait(int milliseconds)
        {
            return done.Wait(milliseconds);
        }

        public void Dispose()
        {
            try { done.Dispose(); } catch { }
        }
    }

    [StructLayout(LayoutKind.Sequential, Pack = 1)]
    internal struct WAVEFORMATEX
    {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    internal sealed class MixFormat
    {
        public int SourceChannels;
        public int SampleRate;
        public int Bits;
        public int EffectiveTag; // 1 = PCM, 3 = IEEE float
        public int OutputChannels;

        public static MixFormat FromPtr(IntPtr ptr)
        {
            WAVEFORMATEX wf = (WAVEFORMATEX)Marshal.PtrToStructure(ptr, typeof(WAVEFORMATEX));
            MixFormat f = new MixFormat();
            f.SourceChannels = wf.nChannels;
            f.SampleRate = (int)wf.nSamplesPerSec;
            f.Bits = wf.wBitsPerSample;
            f.EffectiveTag = wf.wFormatTag;
            if (wf.wFormatTag == 0xFFFE)
            {
                // WAVEFORMATEXTENSIBLE：SubFormat GUID 的 Data1 就是有效格式标签。
                f.EffectiveTag = Marshal.ReadInt32(ptr, 24);
            }
            f.OutputChannels = f.SourceChannels >= 2 ? 2 : 1;
            return f;
        }

        public bool IsSupported
        {
            get
            {
                if (SourceChannels < 1 || SampleRate < 8000 || SampleRate > 384000) return false;
                if (EffectiveTag == 3 && (Bits == 32 || Bits == 64)) return true;
                if (EffectiveTag == 1 && (Bits == 16 || Bits == 24 || Bits == 32)) return true;
                return false;
            }
        }

        public string Describe()
        {
            return string.Format(CultureInfo.InvariantCulture,
                "source_tag={0} source_bits={1} source_channels={2} rate={3} output_channels={4}",
                EffectiveTag, Bits, SourceChannels, SampleRate, OutputChannels);
        }
    }

    internal static class Native
    {
        public static void Check(int hr, string what)
        {
            if (hr < 0) throw new COMException(what + " failed (HRESULT 0x" + hr.ToString("X8") + ")", hr);
        }
    }

    internal sealed class WavWriter : IDisposable
    {
        private readonly FileStream fs;
        private readonly int rate;
        private readonly int channels;
        private long dataBytes;
        public long Frames { get; private set; }

        public WavWriter(string path, int sampleRate, int channelCount)
        {
            rate = sampleRate;
            channels = channelCount;
            string dir = Path.GetDirectoryName(Path.GetFullPath(path));
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            // FileShare.ReadWrite 让录制中也能安全复制快照给 FFmpeg 裁片。
            fs = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete, 1 << 16);
            WriteHeader(0xFFFFFFFFu, 0xFFFFFFFFu);
        }

        private void WriteHeader(uint riffSize, uint dataSize)
        {
            fs.Seek(0, SeekOrigin.Begin);
            BinaryWriter bw = new BinaryWriter(fs, Encoding.ASCII, true);
            bw.Write(Encoding.ASCII.GetBytes("RIFF"));
            bw.Write(riffSize);
            bw.Write(Encoding.ASCII.GetBytes("WAVE"));
            bw.Write(Encoding.ASCII.GetBytes("fmt "));
            bw.Write((uint)16);
            bw.Write((ushort)1); // PCM
            bw.Write((ushort)channels);
            bw.Write((uint)rate);
            bw.Write((uint)(rate * channels * 2));
            bw.Write((ushort)(channels * 2));
            bw.Write((ushort)16);
            bw.Write(Encoding.ASCII.GetBytes("data"));
            bw.Write(dataSize);
            bw.Flush();
        }

        private void WriteBytes(byte[] buf, int offset, int count)
        {
            fs.Write(buf, offset, count);
            dataBytes += count;
        }

        public void WriteSilenceFrames(long frames)
        {
            if (frames <= 0) return;
            int bytesPerFrame = channels * 2;
            byte[] zeros = new byte[Math.Min(65536, (int)Math.Min(int.MaxValue, frames * bytesPerFrame))];
            long remaining = frames * bytesPerFrame;
            while (remaining > 0)
            {
                int n = (int)Math.Min((long)zeros.Length, remaining);
                fs.Write(zeros, 0, n);
                dataBytes += n;
                remaining -= n;
            }
            Frames += frames;
        }

        public void WriteCaptured(IntPtr data, uint frames, MixFormat fmt, bool silent)
        {
            if (frames == 0) return;
            if (silent || data == IntPtr.Zero)
            {
                WriteSilenceFrames(frames);
                return;
            }
            int srcCh = fmt.SourceChannels;
            int outCh = channels;
            int srcBytesPerSample = fmt.Bits / 8;
            int srcFrameBytes = srcCh * srcBytesPerSample;
            int outFrameBytes = outCh * 2;
            byte[] src = new byte[Math.Min(65536, (int)frames * srcFrameBytes + 16)];
            byte[] dst = new byte[Math.Min(65536, (int)frames * outFrameBytes + 16)];
            uint remaining = frames;
            int srcOffset = 0;
            while (remaining > 0)
            {
                int chunkFrames = (int)Math.Min(remaining, (uint)Math.Max(1, 32768 / srcFrameBytes));
                int srcCount = chunkFrames * srcFrameBytes;
                int dstCount = chunkFrames * outFrameBytes;
                if (src.Length < srcCount) src = new byte[srcCount];
                if (dst.Length < dstCount) dst = new byte[dstCount];
                Marshal.Copy(new IntPtr(data.ToInt64() + srcOffset), src, 0, srcCount);
                for (int i = 0; i < chunkFrames; i++)
                {
                    for (int c = 0; c < outCh; c++)
                    {
                        int sourceChannel = c < srcCh ? c : 0;
                        int p = i * srcFrameBytes + sourceChannel * srcBytesPerSample;
                        short s = ReadSample(src, p, fmt.EffectiveTag, fmt.Bits);
                        dst[i * outFrameBytes + c * 2] = (byte)(s & 0xFF);
                        dst[i * outFrameBytes + c * 2 + 1] = (byte)((s >> 8) & 0xFF);
                    }
                }
                WriteBytes(dst, 0, dstCount);
                Frames += chunkFrames;
                remaining -= (uint)chunkFrames;
                srcOffset += srcCount;
            }
        }

        private static short ReadSample(byte[] b, int p, int tag, int bits)
        {
            if (tag == 3)
            {
                double v;
                if (bits == 32) v = BitConverter.ToSingle(b, p);
                else v = BitConverter.ToDouble(b, p);
                if (double.IsNaN(v)) return 0;
                if (v > 1.0) v = 1.0;
                if (v < -1.0) v = -1.0;
                return (short)Math.Round(v * 32767.0);
            }
            if (bits == 16)
            {
                return BitConverter.ToInt16(b, p);
            }
            if (bits == 24)
            {
                int v = b[p] | (b[p + 1] << 8) | (b[p + 2] << 16);
                if ((v & 0x800000) != 0) v |= unchecked((int)0xFF000000);
                return (short)(v >> 8);
            }
            if (bits == 32)
            {
                return (short)(BitConverter.ToInt32(b, p) >> 16);
            }
            return 0;
        }

        public void FinalizeFile()
        {
            fs.Flush();
            long data = dataBytes;
            uint dataSize = data > 0xFFFFFF00L ? 0xFFFFFF00u : (uint)data;
            uint riffSize = dataSize > 0xFFFFFF00u - 36 ? 0xFFFFFF00u : (uint)(36 + dataSize);
            WriteHeader(riffSize, dataSize);
            fs.Flush();
        }

        public void Dispose()
        {
            try { FinalizeFile(); } catch { }
            try { fs.Dispose(); } catch { }
        }
    }

    internal static class Program
    {
        [DllImport("Mmdevapi.dll", EntryPoint = "ActivateAudioInterfaceAsync", CharSet = CharSet.Unicode,
            ExactSpelling = true, PreserveSig = true)]
        private static extern int ActivateAudioInterfaceAsyncNative(
            [MarshalAs(UnmanagedType.LPWStr)] string deviceInterfacePath,
            ref Guid riid,
            ref PropVariantBlob activationParams,
            IActivateAudioInterfaceCompletionHandler completionHandler,
            out IActivateAudioInterfaceAsyncOperation activationOperation);

        private static IAudioClient ActivateProcessLoopback(uint targetProcessId)
        {
            AudioClientActivationParams parameters = new AudioClientActivationParams();
            parameters.ActivationType = 1;
            parameters.ProcessLoopbackParams.TargetProcessId = targetProcessId;
            parameters.ProcessLoopbackParams.ProcessLoopbackMode = 0; // include target process tree
            int size = Marshal.SizeOf(typeof(AudioClientActivationParams));
            IntPtr parametersPtr = Marshal.AllocHGlobal(size);
            IActivateAudioInterfaceAsyncOperation operation = null;
            AudioActivationHandler handler = null;
            try
            {
                Marshal.StructureToPtr(parameters, parametersPtr, false);
                PropVariantBlob pv = PropVariantBlob.FromBlob(parametersPtr, (uint)size);
                handler = new AudioActivationHandler();
                Guid iid = typeof(IAudioClient).GUID;
                int hr = ActivateAudioInterfaceAsyncNative("VAD\\Process_Loopback", ref iid, ref pv, handler, out operation);
                Native.Check(hr, "ActivateAudioInterfaceAsync(process loopback)");
                if (!handler.Wait(6000)) throw new TimeoutException("ActivateAudioInterfaceAsync(process loopback) timed out");
                if (handler.Client == null) throw new COMException("Process loopback activation failed: " + (handler.ErrorText ?? "unknown"));
                return handler.Client;
            }
            finally
            {
                if (operation != null) try { Marshal.ReleaseComObject(operation); } catch { }
                if (handler != null) handler.Dispose();
                Marshal.FreeHGlobal(parametersPtr);
            }
        }

        private static void InitializeProcessLoopbackClient(IAudioClient client)
        {
            WAVEFORMATEX wf = new WAVEFORMATEX();
            wf.wFormatTag = 1; // PCM
            wf.nChannels = 2;
            wf.nSamplesPerSec = 48000;
            wf.wBitsPerSample = 16;
            wf.nBlockAlign = (ushort)(wf.nChannels * wf.wBitsPerSample / 8);
            wf.nAvgBytesPerSec = wf.nSamplesPerSec * wf.nBlockAlign;
            wf.cbSize = 0;
            IntPtr fmtPtr = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(WAVEFORMATEX)));
            try
            {
                Marshal.StructureToPtr(wf, fmtPtr, false);
                int flags = 0x00020000 | unchecked((int)0x80000000) | 0x08000000; // LOOPBACK | AUTOCONVERTPCM | SRC_DEFAULT_QUALITY
                int hr = client.Initialize(0 /* SHARED */, flags, 1000000 /* 100ms */, 0, fmtPtr, IntPtr.Zero);
                Native.Check(hr, "IAudioClient.Initialize(process loopback)");
            }
            finally
            {
                Marshal.FreeHGlobal(fmtPtr);
            }
        }

        private static MixFormat ProcessLoopbackFormat()
        {
            MixFormat f = new MixFormat();
            f.SourceChannels = 2;
            f.SampleRate = 48000;
            f.Bits = 16;
            f.EffectiveTag = 1;
            f.OutputChannels = 2;
            return f;
        }

        private static volatile bool stopRequested;
        private static string metaPath;
        private static string state = "starting";
        private static string errorText = "";
        private static int outRate;
        private static int outChannels;
        private static int sourceRate;
        private static int sourceChannels;
        private static int sourceBits;
        private static int sourceTag;

        private static string JsonEscape(string s)
        {
            if (s == null) return "";
            return s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", " ").Replace("\n", " ");
        }

        private static void WriteMeta()
        {
            if (string.IsNullOrEmpty(metaPath)) return;
            try
            {
                StringBuilder sb = new StringBuilder();
                sb.Append("{");
                sb.Append("\"state\":\"").Append(JsonEscape(state)).Append("\",");
                sb.Append("\"started_unix_ms\":").Append(metaStartedUnixMs.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"ended_unix_ms\":").Append(metaEndedUnixMs.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"sample_rate\":").Append(outRate.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"channels\":").Append(outChannels.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"source_sample_rate\":").Append(sourceRate.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"source_channels\":").Append(sourceChannels.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"source_bits\":").Append(sourceBits.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"source_tag\":").Append(sourceTag.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"frames\":").Append(metaFrames.ToString(CultureInfo.InvariantCulture)).Append(",");
                sb.Append("\"error\":\"").Append(JsonEscape(errorText)).Append("\"");
                sb.Append("}");
                string tmp = metaPath + ".tmp";
                File.WriteAllText(tmp, sb.ToString(), new UTF8Encoding(false));
                if (File.Exists(metaPath)) File.Delete(metaPath);
                File.Move(tmp, metaPath);
            }
            catch { }
        }

        private static long metaStartedUnixMs;
        private static long metaEndedUnixMs;
        private static long metaFrames;

        private static void Fail(string message)
        {
            errorText = message ?? "error";
            state = "failed";
            try { Console.Error.WriteLine("ERROR " + errorText); } catch { }
        }

        private static int RunCapture(string outPath, double seconds, int processId)
        {
            IMMDeviceEnumerator enumerator = null;
            IMMDevice device = null;
            IAudioClient audioClient = null;
            IAudioCaptureClient captureClient = null;
            IntPtr mixPtr = IntPtr.Zero;
            WavWriter writer = null;
            bool started = false;
            try
            {
                MixFormat fmt;
                if (processId > 0)
                {
                    audioClient = ActivateProcessLoopback((uint)processId);
                    fmt = ProcessLoopbackFormat();
                    InitializeProcessLoopbackClient(audioClient);
                }
                else
                {
                    enumerator = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
                    Native.Check(enumerator.GetDefaultAudioEndpoint(EDataFlow.eRender, ERole.eConsole, out device),
                        "GetDefaultAudioEndpoint (no active playback device?)");
                    Guid iidAudioClient = typeof(IAudioClient).GUID;
                    object acObj;
                    Native.Check(device.Activate(ref iidAudioClient, 23 /* CLSCTX_ALL */, IntPtr.Zero, out acObj),
                        "IMMDevice.Activate(IAudioClient)");
                    audioClient = (IAudioClient)acObj;
                    Native.Check(audioClient.GetMixFormat(out mixPtr), "GetMixFormat");
                    fmt = MixFormat.FromPtr(mixPtr);
                }
                sourceRate = fmt.SampleRate;
                sourceChannels = fmt.SourceChannels;
                sourceBits = fmt.Bits;
                sourceTag = fmt.EffectiveTag;
                outRate = fmt.SampleRate;
                outChannels = fmt.OutputChannels;
                Console.Error.WriteLine("FORMAT " + (processId > 0 ? "process-loopback pid=" + processId + " " : "desktop-loopback ") + fmt.Describe());
                if (!fmt.IsSupported)
                {
                    throw new NotSupportedException("unsupported device mix format: PCM/float expected, got " + fmt.Describe());
                }
                if (processId <= 0)
                {
                    const int AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
                    // 桌面回环：共享模式 + loopback，缓冲 500ms，周期传 0（轮询模式）。
                    int hr = audioClient.Initialize(0 /* AUDCLNT_SHAREMODE_SHARED */, AUDCLNT_STREAMFLAGS_LOOPBACK,
                        5000000, 0, mixPtr, IntPtr.Zero);
                    Native.Check(hr, "IAudioClient.Initialize(LOOPBACK)");
                }
                Guid iidCapture = typeof(IAudioCaptureClient).GUID;
                object ccObj;
                Native.Check(audioClient.GetService(ref iidCapture, out ccObj), "IAudioClient.GetService(IAudioCaptureClient)");
                captureClient = (IAudioCaptureClient)ccObj;
                writer = new WavWriter(outPath, fmt.SampleRate, fmt.OutputChannels);

                Stopwatch sw = new Stopwatch();
                sw.Start();
                metaStartedUnixMs = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds;
                Native.Check(audioClient.Start(), "IAudioClient.Start");
                started = true;
                state = "recording";
                WriteMeta();
                Console.Error.WriteLine("STARTED " + metaStartedUnixMs.ToString(CultureInfo.InvariantCulture));

                long writtenFrames = 0;
                long lagThreshold = Math.Max(1, fmt.SampleRate / 8); // 约 125ms 无包才补静音
                long maxPadPerLoop = Math.Max(1, fmt.SampleRate / 4); // 每轮最多补 250ms，避免系统睡眠一次写巨量
                byte[] zeroChunk = new byte[Math.Max(4, Math.Min(65536, fmt.SampleRate * fmt.OutputChannels * 2 / 10))];
                while (!stopRequested)
                {
                    if (seconds > 0 && sw.Elapsed.TotalSeconds >= seconds) break;
                    bool gotAny = false;
                    while (!stopRequested)
                    {
                        uint next;
                        int hrNext = captureClient.GetNextPacketSize(out next);
                        if (hrNext < 0) { Native.Check(hrNext, "GetNextPacketSize"); }
                        if (next == 0) break;
                        IntPtr pdata; uint frames; uint flags; ulong devpos; ulong qpcpos;
                        int hrGet = captureClient.GetBuffer(out pdata, out frames, out flags, out devpos, out qpcpos);
                        if (hrGet < 0) { Native.Check(hrGet, "GetBuffer"); }
                        try
                        {
                            writer.WriteCaptured(pdata, frames, fmt, (flags & 2u) != 0);
                            writtenFrames += frames;
                        }
                        finally { captureClient.ReleaseBuffer(frames); }
                        gotAny = true;
                    }
                    long target = (long)(sw.Elapsed.TotalSeconds * fmt.SampleRate);
                    long deficit = target - writtenFrames;
                    if (deficit > lagThreshold)
                    {
                        // 如果间隔异常巨大（例如系统睡眠），只补少量静音并跳过错过的时段。
                        if (deficit > (long)fmt.SampleRate * 15)
                        {
                            writtenFrames = target - (long)fmt.SampleRate; // 之后最多补 1 秒
                            deficit = (long)fmt.SampleRate;
                            Console.Error.WriteLine("WARN large gap, skipping stale timeline");
                        }
                        long pad = Math.Min(deficit, maxPadPerLoop);
                        writer.WriteSilenceFrames(pad);
                        writtenFrames += pad;
                    }
                    if (!gotAny) Thread.Sleep(10);
                }
                metaFrames = writer.Frames;
            }
            catch (Exception ex)
            {
                Fail(ex.Message);
            }
            finally
            {
                if (started)
                {
                    try { audioClient.Stop(); } catch { }
                }
                if (writer != null)
                {
                    try { writer.FinalizeFile(); } catch { }
                    metaFrames = writer.Frames;
                    writer.Dispose();
                }
                if (captureClient != null) try { Marshal.ReleaseComObject(captureClient); } catch { }
                if (audioClient != null) try { Marshal.ReleaseComObject(audioClient); } catch { }
                if (device != null) try { Marshal.ReleaseComObject(device); } catch { }
                if (enumerator != null) try { Marshal.ReleaseComObject(enumerator); } catch { }
                if (mixPtr != IntPtr.Zero) Marshal.FreeCoTaskMem(mixPtr);
                metaEndedUnixMs = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds;
                if (state != "failed") state = "done";
                WriteMeta();
            }
            return state == "failed" ? 1 : 0;
        }

        private static int Probe(int processId)
        {
            if (processId > 0)
            {
                IAudioClient processClient = null;
                try
                {
                    processClient = ActivateProcessLoopback((uint)processId);
                    InitializeProcessLoopbackClient(processClient);
                    Console.WriteLine("{\"ok\":true,\"mode\":\"game\",\"sample_rate\":48000,\"channels\":2,\"bits\":16,\"pid\":" + processId + "}");
                    return 0;
                }
                catch (Exception ex)
                {
                    Console.WriteLine("{\"ok\":false,\"mode\":\"game\",\"error\":\"" + JsonEscape(ex.Message) + "\"}");
                    return 2;
                }
                finally
                {
                    if (processClient != null) try { Marshal.ReleaseComObject(processClient); } catch { }
                }
            }
            IMMDeviceEnumerator enumerator = null;
            IMMDevice device = null;
            IntPtr mixPtr = IntPtr.Zero;
            try
            {
                enumerator = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
                Native.Check(enumerator.GetDefaultAudioEndpoint(EDataFlow.eRender, ERole.eConsole, out device),
                    "GetDefaultAudioEndpoint");
                Guid iidAudioClient = typeof(IAudioClient).GUID;
                object acObj;
                Native.Check(device.Activate(ref iidAudioClient, 23, IntPtr.Zero, out acObj), "Activate");
                IAudioClient ac = (IAudioClient)acObj;
                Native.Check(ac.GetMixFormat(out mixPtr), "GetMixFormat");
                MixFormat fmt = MixFormat.FromPtr(mixPtr);
                Console.WriteLine(string.Format(CultureInfo.InvariantCulture,
                    "{{\"ok\":{0},\"sample_rate\":{1},\"channels\":{2},\"source_channels\":{3},\"bits\":{4},\"tag\":{5},\"detail\":\"{6}\"}}",
                    fmt.IsSupported ? "true" : "false", fmt.SampleRate, fmt.OutputChannels, fmt.SourceChannels,
                    fmt.Bits, fmt.EffectiveTag, fmt.Describe()));
                Marshal.ReleaseComObject(ac);
                return fmt.IsSupported ? 0 : 3;
            }
            catch (Exception ex)
            {
                Console.WriteLine("{\"ok\":false,\"error\":\"" + JsonEscape(ex.Message) + "\"}");
                return 2;
            }
            finally
            {
                if (mixPtr != IntPtr.Zero) Marshal.FreeCoTaskMem(mixPtr);
                if (device != null) try { Marshal.ReleaseComObject(device); } catch { }
                if (enumerator != null) try { Marshal.ReleaseComObject(enumerator); } catch { }
            }
        }

        private static int Main(string[] args)
        {
            bool probe = false;
            string outPath = null;
            double seconds = 0;
            int processId = 0;
            metaPath = null;
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "--probe") probe = true;
                else if (a == "--out" && i + 1 < args.Length) outPath = args[++i];
                else if (a == "--meta" && i + 1 < args.Length) metaPath = args[++i];
                else if (a == "--seconds" && i + 1 < args.Length) double.TryParse(args[++i], NumberStyles.Float, CultureInfo.InvariantCulture, out seconds);
                else if (a == "--pid" && i + 1 < args.Length) int.TryParse(args[++i], NumberStyles.Integer, CultureInfo.InvariantCulture, out processId);
            }
            if (probe) return Probe(processId);
            if (string.IsNullOrEmpty(outPath))
            {
                Console.Error.WriteLine("usage: 桌面声音采集器 --probe [--pid N] | --out <wav> [--meta <json>] [--seconds N] [--pid N]");
                return 2;
            }
            if (string.IsNullOrEmpty(metaPath)) metaPath = outPath + ".meta.json";
            Thread inputThread = new Thread(delegate()
            {
                try
                {
                    while (true)
                    {
                        string line = Console.In.ReadLine();
                        if (line == null) { stopRequested = true; break; }
                        line = line.Trim().ToLowerInvariant();
                        if (line == "q" || line == "quit" || line == "stop") { stopRequested = true; break; }
                    }
                }
                catch { stopRequested = true; }
            });
            inputThread.IsBackground = true;
            inputThread.Start();
            return RunCapture(outPath, seconds, processId);
        }
    }
}
