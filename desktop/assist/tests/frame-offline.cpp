// 虚构黑白卡只进内存，复用 MiniRTC 软件编解码及 SI-02B 查看器的像素转换。
// 默认无窗口。显式传目录仅在独立桌面验证自建查看器，不采集桌面或连接网络。
#include "../upstream/agent/viewer_window.cpp"
#include "video/encode/openh264/openh264_encoder.h"
#include "video/decode/openh264/openh264_decoder.h"

#include "viewer-offline.h"

int wmain(int argc, wchar_t** argv) {
  if ((argc == 3 || argc == 4) && std::wstring(argv[1]) == L"--restore")
    return shangheng::assist::ViewerTest::Restore(argv[2], argc == 4 ? _wtoi(argv[3]) : 0);
  using namespace minirtc;
  constexpr int w = 320, h = 192;
  auto clock = std::make_shared<SystemClock>();
  OpenH264Encoder encoder(clock);
  OpenH264Decoder decoder(clock, false);
  MediaCodecConfig config;
  config.init_width = w;
  config.init_height = h;
  config.max_frame_rate = 15;
  if (encoder.Init(config) || decoder.Init()) return 1;

  std::vector<uint8_t> nv12(w * h * 3 / 2, 128);
  std::fill_n(nv12.data(), w * h / 2, 16);
  std::fill_n(nv12.data() + w * h / 2, w * h / 2, 235);
  RawFrame input(nv12.data(), nv12.size(), w, h);
  input.SetCapturedTimestamp(clock->CurrentTimeUs());
  int frames = 0;
  bool valid = false;
  int decode_status = -1;
  std::vector<uint8_t> decoded;
  int status = encoder.Encode(input, [&](const EncodedFrame& encoded) {
    if (encoded.FrameType() != kVideoFrameKey || !encoded.Size()) return -1;
    auto compressed = std::make_unique<ReceivedFrame>(encoded.Buffer(), encoded.Size());
    compressed->SetKeyFrame(true);
    decode_status = decoder.Decode(std::move(compressed), [&](const DecodedFrame* frame) {
      ++frames;
      if (!frame || !frame->Buffer() || frame->Width() != w || frame->Height() != h ||
          frame->Size() != nv12.size()) return;
      std::vector<uint8_t> pixels(w * h * 4);
      shangheng::assist::ConvertNv12ToBgra(frame->Buffer(), w, h, pixels.data());
      if (argc == 2) decoded.assign(frame->Buffer(), frame->Buffer() + frame->Size());
      const int top = (h / 4 * w + w / 2) * 4;
      const int bottom = (3 * h / 4 * w + w / 2) * 4;
      valid = pixels[top + 3] == 255 && pixels[bottom + 3] == 255;
      for (int c = 0; c < 3; ++c)
        valid = valid && pixels[top + c] < 16 && pixels[bottom + c] > 239;
    });
    return decode_status;
  });
  if (status || decode_status || frames != 1 || !valid) return 2;
  std::puts("OpenH264 320x192 IDR -> NV12 -> BGRA OK");
  if (argc == 2) return shangheng::assist::ViewerTest::Run(argv[1], decoded, w, h);
  return 0;
}
