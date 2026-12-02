#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shellapi.h>

#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace {
constexpr size_t windows_path_limit = 32768;
constexpr DWORD crt_version_high = AUTO_CONTENT_CRT_VERSION_HIGH;
constexpr DWORD crt_version_low = AUTO_CONTENT_CRT_VERSION_LOW;
constexpr wchar_t usage[] = L"Usage: Auto Content.exe [--headless] [--data-dir PATH] "
                            L"[--model-dir PATH] [--port NUMBER] [PROJECT.acproject]";

bool valid_handle(HANDLE handle) {
    return handle && handle != INVALID_HANDLE_VALUE;
}

struct Handle {
    HANDLE value = nullptr;
    ~Handle() {
        if (valid_handle(value)) CloseHandle(value);
    }
    Handle() = default;
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
};

struct Options {
    bool headless = false;
    std::wstring data_dir, model_dir, port, project;
};

std::wstring absolute_path(const std::wstring& input) {
    std::wstring output(windows_path_limit, L'\0');
    const DWORD length = GetFullPathNameW(input.c_str(), static_cast<DWORD>(output.size()), output.data(), nullptr);
    if (!length || length >= output.size()) return {};
    output.resize(length);
    return output;
}

bool valid_port(const std::wstring& text) {
    if (text.size() > 5 || text.find_first_not_of(L"0123456789") != std::wstring::npos) return false;
    return std::stoul(text) <= 65535;
}

bool project_argument(std::wstring_view value) {
    constexpr std::wstring_view suffix = L".acproject";
    if (value.size() <= suffix.size() || value.starts_with(L"-") || value.find(L'"') != std::wstring_view::npos) {
        return false;
    }
    const auto ending = value.substr(value.size() - suffix.size());
    const int length = static_cast<int>(suffix.size());
    return CompareStringOrdinal(ending.data(), length, suffix.data(), length, TRUE) == CSTR_EQUAL;
}

bool parse_options(int count, wchar_t** arguments, Options& options) {
    bool parsed_headless = false;
    for (int index = 1; index < count; ++index) {
        const std::wstring flag = arguments[index];
        if (flag == L"--headless") {
            if (parsed_headless) return false;
            parsed_headless = true;
            continue;
        }
        if (project_argument(flag)) {
            if (!options.project.empty()) return false;
            options.project = absolute_path(flag);
            if (options.project.empty()) return false;
            continue;
        }
        std::wstring* destination = nullptr;
        if (flag == L"--data-dir") destination = &options.data_dir;
        if (flag == L"--model-dir") destination = &options.model_dir;
        if (flag == L"--port") destination = &options.port;
        if (!destination || !destination->empty() || ++index == count) return false;

        const std::wstring value = arguments[index];
        if (value.empty()) return false;
        if (destination == &options.port) {
            if (!valid_port(value)) return false;
            *destination = value;
        } else {
            if (value.starts_with(L"--") || value.find(L'"') != std::wstring::npos) return false;
            *destination = absolute_path(value);
            if (destination->empty()) return false;
        }
    }
    return true;
}

int fail(const std::wstring& message, bool headless = false) {
    if (!headless) {
        MessageBoxW(nullptr, message.c_str(), L"Auto Content", MB_OK | MB_ICONERROR | MB_SETFOREGROUND);
        return 1;
    }
    const HANDLE error = GetStdHandle(STD_ERROR_HANDLE);
    const std::wstring line = message + L"\r\n";
    DWORD written = 0;
    if (valid_handle(error) && !WriteConsoleW(error, line.c_str(), static_cast<DWORD>(line.size()), &written, nullptr)) {
        const int length = static_cast<int>(line.size());
        const int bytes = WideCharToMultiByte(CP_UTF8, 0, line.c_str(), length, nullptr, 0, nullptr, nullptr);
        std::string utf8(bytes, '\0');
        WideCharToMultiByte(CP_UTF8, 0, line.c_str(), length, utf8.data(), bytes, nullptr, nullptr);
        WriteFile(error, utf8.data(), static_cast<DWORD>(utf8.size()), &written, nullptr);
    }
    return 1;
}

std::wstring windows_error(const std::wstring& action, DWORD code) {
    return action + L"\n\nWindows error " + std::to_wstring(code) + L".";
}

std::wstring app_directory() {
    std::wstring path(windows_path_limit, L'\0');
    const DWORD length = GetModuleFileNameW(nullptr, path.data(), static_cast<DWORD>(path.size()));
    if (!length || length >= path.size()) return {};
    path.resize(length);
    return path.substr(0, path.find_last_of(L'\\') + 1) + L"App";
}

bool current_runtime_file(const std::wstring& path) {
    const DWORD size = GetFileVersionInfoSizeW(path.c_str(), nullptr);
    if (!size) return false;
    std::vector<BYTE> data(size);
    void* info = nullptr;
    UINT length = 0;
    if (!GetFileVersionInfoW(path.c_str(), 0, size, data.data())
        || !VerQueryValueW(data.data(), L"\\", &info, &length)
        || length < sizeof(VS_FIXEDFILEINFO)) return false;
    const auto& version = *static_cast<const VS_FIXEDFILEINFO*>(info);
    return version.dwSignature == 0xFEEF04BD
        && (version.dwFileVersionMS > crt_version_high
            || (version.dwFileVersionMS == crt_version_high && version.dwFileVersionLS >= crt_version_low));
}

bool current_system_runtime() {
    std::wstring system(windows_path_limit, L'\0');
    const UINT length = GetSystemDirectoryW(system.data(), static_cast<UINT>(system.size()));
    if (!length || length >= system.size()) return false;
    system.resize(length);
    for (const auto dll : {L"vcruntime140.dll", L"vcruntime140_1.dll", L"msvcp140.dll", L"msvcp140_1.dll", L"vcomp140.dll"}) {
        if (!current_runtime_file(system + L"\\" + dll)) return false;
    }
    return true;
}

std::wstring runtime_help() {
    const auto dotted = [](DWORD pair) {
        return std::to_wstring(HIWORD(pair)) + L"." + std::to_wstring(LOWORD(pair));
    };
    return L"Install or update the x64 Microsoft Visual C++ Redistributable to "
        + dotted(crt_version_high) + L"." + dotted(crt_version_low) + L" or newer, then open Auto Content again."
        L"\n\nhttps://learn.microsoft.com/cpp/windows/latest-supported-vc-redist";
}

void append_argument(std::wstring& command, const std::wstring& value) {
    // Match the Windows C runtime's rules for quotes and runs of backslashes.
    command += L'"';
    size_t backslashes = 0;
    for (const wchar_t character : value) {
        if (character == L'\\') {
            ++backslashes;
            continue;
        }
        command.append(backslashes * (character == L'"' ? 2 : 1), L'\\');
        backslashes = 0;
        if (character == L'"') command += L'\\';
        command += character;
    }
    command.append(backslashes * 2, L'\\');
    command += L'"';
}

HANDLE child_standard_handle(DWORD stream, DWORD access) {
    const HANDLE original = GetStdHandle(stream);
    HANDLE inherited = nullptr;
    if (valid_handle(original)
        && DuplicateHandle(GetCurrentProcess(), original, GetCurrentProcess(), &inherited, 0, TRUE, DUPLICATE_SAME_ACCESS)) {
        return inherited;
    }
    SECURITY_ATTRIBUTES attributes{sizeof(attributes), nullptr, TRUE};
    return CreateFileW(L"NUL", access, FILE_SHARE_READ | FILE_SHARE_WRITE, &attributes, OPEN_EXISTING, 0, nullptr);
}

int launch(const Options& options) {
    const auto app = app_directory();
    if (app.empty()) return fail(L"Auto Content could not find its portable folder.", options.headless);
    const std::wstring executable = app + (options.headless ? L"\\.runtime\\python.exe" : L"\\.runtime\\pythonw.exe");
    const DWORD attributes = GetFileAttributesW(executable.c_str());
    if (attributes == INVALID_FILE_ATTRIBUTES || (attributes & FILE_ATTRIBUTE_DIRECTORY)) {
        return fail(L"Extract the complete Auto Content ZIP into a writable folder. Keep Auto Content.exe beside "
                    L"the App folder.", options.headless);
    }
    if (!current_system_runtime()) return fail(runtime_help(), options.headless);

    std::wstring command;
    append_argument(command, executable);
    command += L" -B -m auto_content.portable open --installed";
    if (options.headless) command += L" --headless";
    for (const auto& argument : {std::pair{L" --data-dir ", &options.data_dir},
                                 std::pair{L" --model-dir ", &options.model_dir},
                                 std::pair{L" --port ", &options.port},
                                 std::pair{L" --project ", &options.project}}) {
        if (argument.second->empty()) continue;
        command += argument.first;
        append_argument(command, *argument.second);
    }
    if (command.size() >= windows_path_limit) return fail(L"The launch paths are too long.", options.headless);

    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    DWORD flags = 0;
    Handle input, output, error, job, process, thread;
    if (options.headless) {
        job.value = CreateJobObjectW(nullptr, nullptr);
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if (!valid_handle(job.value)
            || !SetInformationJobObject(job.value, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
            return fail(windows_error(L"Auto Content could not track its headless process.", GetLastError()), true);
        }
        flags = CREATE_SUSPENDED;
        if (!GetConsoleCP()) flags |= CREATE_NO_WINDOW;
        input.value = child_standard_handle(STD_INPUT_HANDLE, GENERIC_READ);
        output.value = child_standard_handle(STD_OUTPUT_HANDLE, GENERIC_WRITE);
        error.value = child_standard_handle(STD_ERROR_HANDLE, GENERIC_WRITE);
        if (!valid_handle(input.value) || !valid_handle(output.value) || !valid_handle(error.value)) {
            return fail(L"Auto Content could not open the headless input and output streams.", true);
        }
        startup.dwFlags = STARTF_USESTDHANDLES;
        startup.hStdInput = input.value;
        startup.hStdOutput = output.value;
        startup.hStdError = error.value;
    }
    PROCESS_INFORMATION child{};
    if (!CreateProcessW(executable.c_str(), command.data(), nullptr, nullptr, options.headless, flags,
                        nullptr, app.c_str(), &startup, &child)) {
        return fail(windows_error(L"Auto Content could not start its bundled Python runtime.", GetLastError()), options.headless);
    }
    process.value = child.hProcess;
    thread.value = child.hThread;
    if (options.headless && (!AssignProcessToJobObject(job.value, process.value) || ResumeThread(thread.value) == DWORD(-1))) {
        const DWORD code = GetLastError();
        TerminateProcess(process.value, 1);
        return fail(windows_error(L"Auto Content could not start its headless process.", code), true);
    }

    DWORD result = 0;
    if (WaitForSingleObject(process.value, INFINITE) != WAIT_OBJECT_0 || !GetExitCodeProcess(process.value, &result)) {
        return fail(windows_error(L"Auto Content could not read its exit status.", GetLastError()), options.headless);
    }
    if (result >= 0x80000000) {
        return fail(windows_error(L"Auto Content's bundled Python runtime stopped unexpectedly.", result), options.headless);
    }
    return static_cast<int>(result);
}
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) {
    int count = 0;
    wchar_t** arguments = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!arguments) return fail(L"Auto Content could not read its launch arguments.");
    Options options;
    // Report invalid terminal arguments on stderr even if parsing stops before --headless.
    for (int index = 1; index < count; ++index) {
        if (std::wstring_view(arguments[index]) == L"--headless") options.headless = true;
    }
    if (options.headless && !valid_handle(GetStdHandle(STD_OUTPUT_HANDLE))
        && !valid_handle(GetStdHandle(STD_ERROR_HANDLE))) AttachConsole(ATTACH_PARENT_PROCESS);
    const bool valid = parse_options(count, arguments, options);
    LocalFree(arguments);
    return valid ? launch(options) : fail(usage, options.headless);
}
