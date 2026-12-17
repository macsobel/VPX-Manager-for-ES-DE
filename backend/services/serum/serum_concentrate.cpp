// serum-concentrate — convert a Serum .cRZ colorization into the
// .cROMc "concentrate" file that VPX 10.9 (libserum 3.x) can load.
//
//   serum-concentrate <input.crz> <output.cROMc>
//
// Exit codes: 0 success; 2 usage error; 3 the colorization failed to
// load; 4 it loaded but no concentrate was produced; 5 local I/O
// error. On failure a single-line reason is printed to stderr.
//
// How it works: libserum's loader expects the layout
// <altcolor>/<rom>/<rom>.cRZ and, when it loads a raw .cRZ/.cROM
// source, writes the current-format concentrate next to it
// (Serum_SaveConcentrate). This tool stages the input file into a
// throwaway directory in exactly that layout, loads it with
// PPUC/libserum v2.8.2 (the last release line that reads .cRZ), and
// copies the generated concentrate to the requested output path.
// The concentrate it writes is format version 9, which libserum 3.x
// explicitly accepts (see SERUM_CONCENTRATE_VERSION_STABLE in
// libserum 3.0.0's serum-version.h).
//
// Built against PPUC/libserum, pinned at tag v2.8.2:
//   https://github.com/PPUC/libserum  (GPL — see NOTICE.md)

#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <string>
#include <system_error>
#include <unistd.h>

#include "serum-decode.h"

namespace fs = std::filesystem;

namespace {

// The last few libserum log lines, kept so a failure can surface a
// meaningful one-line reason instead of libserum's generic error.
std::string g_lastLogLine;

void CaptureLog(const char* format, va_list args, const void*) {
  char buffer[2048];
  std::vsnprintf(buffer, sizeof(buffer), format, args);
  std::string line(buffer);
  while (!line.empty() &&
         (line.back() == '\n' || line.back() == '\r' || line.back() == ' '))
    line.pop_back();
  if (!line.empty()) g_lastLogLine = line;
}

int Fail(int code, const std::string& reason) {
  std::fprintf(stderr, "%s\n", reason.c_str());
  return code;
}

std::string FailureReason() {
  const char* lastError = Serum_GetLastErrorMessage();
  if (lastError && lastError[0]) return lastError;
  if (!g_lastLogLine.empty()) return g_lastLogLine;
  return "libserum could not load the colorization.";
}

}  // namespace

int main(int argc, char** argv) {
  if (argc != 3) {
    return Fail(2, "usage: serum-concentrate <input.crz> <output.cROMc>");
  }
  const fs::path input = argv[1];
  const fs::path output = argv[2];

  std::error_code ec;
  if (!fs::is_regular_file(input, ec)) {
    return Fail(5, "input file not found: " + input.string());
  }
  // The ROM name is the file's stem: afm_113b.cRZ -> afm_113b.
  const std::string rom = input.stem().string();
  if (rom.empty()) {
    return Fail(2, "input filename has no usable ROM name: " + input.string());
  }

  // Stage <tmp>/altcolor/<rom>/<rom>.cRZ — the layout Serum_Load
  // searches. The temp tree is removed on every exit path below.
  const fs::path stage =
      fs::temp_directory_path(ec) /
      ("serum-concentrate-" + std::to_string(::getpid()));
  if (ec) return Fail(5, "could not locate a temp directory.");
  struct StageGuard {
    fs::path path;
    ~StageGuard() {
      std::error_code ignored;
      fs::remove_all(path, ignored);
    }
  } guard{stage};

  const fs::path romDir = stage / "altcolor" / rom;
  fs::create_directories(romDir, ec);
  if (ec) return Fail(5, "could not create the staging directory.");
  const fs::path staged = romDir / (rom + ".cRZ");
  fs::copy_file(input, staged, ec);
  if (ec) return Fail(5, "could not stage the input file: " + ec.message());

  Serum_SetLogCallback(&CaptureLog, nullptr);
  Serum_SetGenerateCRomC(true);
  const std::string altcolorDir = (stage / "altcolor").string();
  Serum_Frame_Struc* frame =
      Serum_Load(altcolorDir.c_str(), rom.c_str(),
                 FLAG_REQUEST_32P_FRAMES | FLAG_REQUEST_64P_FRAMES);
  if (!frame) {
    const std::string reason = FailureReason();
    Serum_Dispose();
    return Fail(3, reason);
  }

  // Serum_Load writes <rom>.cROMc next to the staged source when the
  // load came from the raw file.
  const fs::path concentrate = romDir / (rom + ".cROMc");
  const bool produced = fs::is_regular_file(concentrate, ec) &&
                        fs::file_size(concentrate, ec) > 0;
  Serum_Dispose();
  if (!produced) {
    return Fail(4, "the colorization loaded but no .cROMc was produced.");
  }

  if (output.has_parent_path()) {
    fs::create_directories(output.parent_path(), ec);
    if (ec) return Fail(5, "could not create the output directory.");
  }
  fs::copy_file(concentrate, output, fs::copy_options::overwrite_existing, ec);
  if (ec) return Fail(5, "could not write the output file: " + ec.message());
  return 0;
}
