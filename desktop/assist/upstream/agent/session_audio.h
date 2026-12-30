#pragma once

#include "process_audio_loopback.h"
#include <initguid.h>
#include <propkey.h>
#include "vb_cable_endpoint.h"
#include <system_audio_format.h>
#include <stream_names.h>
#include <mmsystem.h>
#include <mmddk.h>
#include <array>
#include <functional>
#include <mutex>

namespace shangheng::assist {

// 受管窗口不启动原版 SDL 主循环。系统声音沿用 CrossDesk 的 WASAPI 采集，
// WinMM 仅负责本机设备和固定长度的 PCM 缓冲，不安装或更改默认音频设备。
class SessionAudio {
  static constexpr int samples = crossdesk::system_audio::kSamplesPerPacket;
  struct Block {
    WAVEHDR header{};
    short data[samples * 2]{};
    void Init(int channels) {
      header = {};
      header.lpData = reinterpret_cast<char*>(data);
      header.dwBufferLength = samples * channels * sizeof(short);
    }
  };
  std::array<Block, 6> in_{}, out_{};
  HWAVEIN mic_{};
  HWAVEOUT speaker_{};
  HANDLE ready_{};
  std::thread reader_;
  std::atomic<bool> sending_{false};
  crossdesk::ProcessAudioLoopback loopback_;
  std::mutex output_;
  size_t filled_ = 0;
  std::array<char, samples * 4> packet_{};

  static WAVEFORMATEX Format(WORD channels) {
    return {WAVE_FORMAT_PCM, channels, 48000, DWORD(96000 * channels), WORD(2 * channels), 16, 0};
  }

  static UINT Cable() {
    using namespace Microsoft::WRL;
    const auto hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    struct Init { HRESULT hr; ~Init() { if (SUCCEEDED(hr)) CoUninitialize(); } } init{hr};
    ComPtr<IMMDeviceEnumerator> devices;
    if (FAILED(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                                IID_PPV_ARGS(&devices)))) return WAVE_MAPPER;
    for (UINT i = 0; i < waveOutGetNumDevs(); ++i) {
      wchar_t id[512]{};
      ComPtr<IMMDevice> endpoint;
      if (waveOutMessage(reinterpret_cast<HWAVEOUT>(UINT_PTR(i)), DRV_QUERYFUNCTIONINSTANCEID,
                         DWORD_PTR(id), sizeof(id)) == MMSYSERR_NOERROR &&
          SUCCEEDED(devices->GetDevice(id, &endpoint)) && crossdesk::IsVbCableEndpoint(endpoint.Get())) return i;
    }
    return WAVE_MAPPER;
  }

 public:
  using Send = std::function<void(const char*, size_t)>;
  ~SessionAudio() { Capture(false, false, {}); Playback(false, false); }
  static bool Supports(bool admin, bool mic) {
    if (admin) return mic ? waveInGetNumDevs() != 0 : waveOutGetNumDevs() != 0;
    return mic ? Cable() != WAVE_MAPPER : crossdesk::ProcessAudioLoopback::IsSupported();
  }

  bool Capture(bool mic, bool open, Send send) {
    sending_ = false;
    loopback_.Stop();
    if (ready_) SetEvent(ready_);
    if (reader_.joinable()) reader_.join();
    if (mic_) {
      waveInReset(mic_);
      for (auto& b : in_) waveInUnprepareHeader(mic_, &b.header, sizeof(WAVEHDR));
      waveInClose(mic_);
      mic_ = nullptr;
    }
    if (ready_) { CloseHandle(ready_); ready_ = nullptr; }
    SecureZeroMemory(&in_, sizeof(in_));
    SecureZeroMemory(&packet_, sizeof(packet_));
    filled_ = 0;
    if (!open) return true;
    sending_ = true;
    if (!mic) return loopback_.Start([this, send](unsigned char* data, size_t bytes, const char*) {
      while (sending_ && bytes) {
        const auto n = std::min(bytes, packet_.size() - filled_);
        memcpy(packet_.data() + filled_, data, n);
        data += n;
        bytes -= n;
        filled_ += n;
        if (filled_ == packet_.size()) {
          send(packet_.data(), filled_);
          filled_ = 0;
        }
      }
    });
    auto fmt = Format(1);
    ready_ = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    if (!ready_ || waveInOpen(&mic_, WAVE_MAPPER, &fmt, DWORD_PTR(ready_), 0, CALLBACK_EVENT))
      return false;
    for (auto& b : in_) {
      b.Init(1);
      if (waveInPrepareHeader(mic_, &b.header, sizeof(WAVEHDR)) ||
          waveInAddBuffer(mic_, &b.header, sizeof(WAVEHDR))) return false;
    }
    if (waveInStart(mic_)) return false;
    reader_ = std::thread([this, send] {
      size_t next = 0;
      while (sending_ && WaitForSingleObject(ready_, INFINITE) == WAIT_OBJECT_0) {
        while (sending_ && (in_[next].header.dwFlags & WHDR_DONE)) {
          auto& h = in_[next].header;
          if (h.dwBytesRecorded == h.dwBufferLength) send(h.lpData, h.dwBytesRecorded);
          if (waveInAddBuffer(mic_, &h, sizeof(h))) return;
          next = (next + 1) % in_.size();
        }
      }
    });
    return true;
  }

  bool Playback(bool mic, bool open) {
    std::lock_guard lock(output_);
    if (speaker_) {
      waveOutReset(speaker_);
      for (auto& b : out_) waveOutUnprepareHeader(speaker_, &b.header, sizeof(WAVEHDR));
      waveOutClose(speaker_);
      speaker_ = nullptr;
      SecureZeroMemory(&out_, sizeof(out_));
    }
    if (!open) return true;
    UINT id = mic ? Cable() : WAVE_MAPPER;
    if (mic && id == WAVE_MAPPER) return false;
    auto fmt = Format(mic ? 1 : 2);
    if (waveOutOpen(&speaker_, id, &fmt, 0, 0, CALLBACK_NULL)) return false;
    for (auto& b : out_) {
      b.Init(fmt.nChannels);
      if (waveOutPrepareHeader(speaker_, &b.header, sizeof(WAVEHDR))) return false;
    }
    return true;
  }

  bool Play(const void* data, size_t size) {
    std::lock_guard lock(output_);
    if (!speaker_ || !data || size != out_.front().header.dwBufferLength) return false;
    for (auto& b : out_) if (!(b.header.dwFlags & WHDR_INQUEUE)) {
      memcpy(b.data, data, size);
      return waveOutWrite(speaker_, &b.header, sizeof(WAVEHDR)) == MMSYSERR_NOERROR;
    }
    return true;  // 只丢弃迟到的声音，不积累跨会话队列。
  }
};
}  // namespace shangheng::assist
