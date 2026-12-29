/*
 * Folio 1.2.0, Windows x64 GUI bootstrapper. No CRT and no shell.
 * Only use CPython registrations, conventional local installations and a fixed script next to this application.
 * On Windows, this file also builds directly with MSVC and the Windows SDK:
 * cl /nologo /O1 /GS- /Zl /utf-8 launcher.c /link /entry:folio_entry /subsystem:windows /nodefaultlib kernel32.lib advapi32.lib user32.lib /out:Folio.exe
 */
#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#define CALL(fn) fn
#else
/* ABI declarations for the Linux cross-build, see build.py. */
typedef unsigned int DWORD;
typedef unsigned short W;
typedef void *HANDLE;
typedef void *HKEY;
typedef int BOOL;
typedef struct {
    DWORD cb;
    W *reserved, *desktop, *title;
    DWORD x, y, width, height, x_chars, y_chars, color, flags;
    W show, reserved_count;
    void *extra;
    HANDLE input, output, error;
} STARTUPINFOW;
typedef struct { HANDLE hProcess, hThread; DWORD pid, tid; } PROCESS_INFORMATION;
_Static_assert(sizeof(STARTUPINFOW) == 104 && sizeof(PROCESS_INFORMATION) == 24, "Win64");
_Static_assert(sizeof(L'A') == 2 && sizeof(void *) == 8, "Use -fshort-wchar -m64");
#define API(ret, fn, ...) extern ret (*__imp_##fn)(__VA_ARGS__)
#define CALL(fn) (*__imp_##fn)
API(DWORD, GetEnvironmentVariableW, const W *, W *, DWORD);
API(DWORD, GetModuleFileNameW, HANDLE, W *, DWORD);
API(DWORD, GetFileAttributesW, const W *);
API(BOOL, CreateProcessW, const W *, W *, void *, void *, BOOL, DWORD, void *, const W *,
    STARTUPINFOW *, PROCESS_INFORMATION *);
API(DWORD, WaitForSingleObject, HANDLE, DWORD);
API(BOOL, GetExitCodeProcess, HANDLE, DWORD *);
API(BOOL, CloseHandle, HANDLE);
API(void, ExitProcess, DWORD);
API(int, MessageBoxW, HANDLE, const W *, const W *, DWORD);
API(int, RegGetValueW, HKEY, const W *, const W *, DWORD, DWORD *, void *, DWORD *);
#define HKEY_CURRENT_USER ((HKEY)-2147483647LL)
#define HKEY_LOCAL_MACHINE ((HKEY)-2147483646LL)
#define RRF_RT_REG_SZ 2u
#define RRF_SUBKEY_WOW6432KEY 0x20000u
#define FILE_ATTRIBUTE_DIRECTORY 0x10u
#define FILE_ATTRIBUTE_REPARSE_POINT 0x400u
#define INVALID_FILE_ATTRIBUTES 0xffffffffu
#define CREATE_NO_WINDOW 0x08000000u
#define MB_ICONERROR 0x10u
#define WAIT_OBJECT_0 0u
#endif

#if defined(_WIN32)
typedef WCHAR W;
#endif

#define CAP 32767u
static W folder[CAP], script[CAP], command[CAP], python[CAP];
static STARTUPINFOW startup;
static PROCESS_INFORMATION child;
static DWORD child_code;

static void fail(const W *message)
{
    static const W * const volatile caption = L"Фолио";
    CALL(MessageBoxW)(0, message, caption, MB_ICONERROR);
    CALL(ExitProcess)(1);
}

static void append(W *dst, const W *src)
{
    DWORD pos = 0;
    while (dst[pos]) ++pos;
    while (*src) {
        if (pos >= CAP - 1) {
            fail(L"Слишком длинный путь. Перенесите папку Фолио ближе к корню диска.");
            return;
        }
        dst[pos++] = *src++;
    }
    dst[pos] = 0;
}

static int exists(const W *path, DWORD exclusions)
{
    DWORD attr = CALL(GetFileAttributesW)(path);
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & (FILE_ATTRIBUTE_DIRECTORY | exclusions));
}

static int local_path(const W *p)
{
    if (!((p[0] >= L'A' && p[0] <= L'Z') || (p[0] >= L'a' && p[0] <= L'z'))
            || p[1] != L':' || p[2] != L'\\') return 0;
    while (*p) if (*p++ == L'"') return 0;
    return 1;
}

static int run_pythonw(void)
{
    DWORD n = 0;
    while (python[n]) ++n;
    if (python[n-1] != L'\\') append(python, L"\\");
    append(python, L"pythonw.exe");
    if (!exists(python, FILE_ATTRIBUTE_REPARSE_POINT)) return 0;

    command[0] = 0;
    append(command, L"\"");
    append(command, python);
    append(command, L"\" -E -s -B \"");
    append(command, script);
    append(command, L"\"");
    startup.cb = sizeof(startup);
    return CALL(CreateProcessW)(python, command, 0, 0, 0, CREATE_NO_WINDOW,
                                0, folder, &startup, &child);
}

/* PEP 514. The default InstallPath value is the interpreter directory.
 * Only start the standard windowed executable in that directory.
 * No PATH search, WindowsApps aliases, package manager, or download fallback. */
static int try_version(HKEY root, DWORD view, W minor, const W *suffix)
{
    static W key[128] = L"Software\\Python\\PythonCore\\3.10";
    const DWORD offset = sizeof(L"Software\\Python\\PythonCore\\3.1") / sizeof(W) - 1;
    DWORD bytes = sizeof(python);
    key[offset] = minor;
    key[offset+1] = 0;
    /* Only constant suffixes below, the key always fits in 128 WCHARs. */
    append(key, suffix);
    append(key, L"\\InstallPath");
    if (CALL(RegGetValueW)(root, key, 0, RRF_RT_REG_SZ | view, 0, python, &bytes)
        || bytes < 8 || bytes >= sizeof(python) - 32 || !local_path(python)) return 0;
    return run_pythonw();
}

/* Install Manager and the traditional per-user CPython installer. Read
 * conventional runtime directories directly, without activating app aliases. */
static int installed_dir(const W *base, const W *prefix, W digit, const W *suffix)
{
    W tail[2];
    tail[0] = digit;
    tail[1] = 0;
    python[0] = 0;
    append(python, base);
    append(python, prefix);
    append(python, tail);
    append(python, suffix);
    return run_pythonw();
}

static int launch(void)
{
    for (W digit = L'9'; digit >= L'0'; --digit) {
        if (try_version(HKEY_CURRENT_USER, 0, digit, L"")
            || try_version(HKEY_CURRENT_USER, 0, digit, L"-64")
            || try_version(HKEY_LOCAL_MACHINE, 0, digit, L"")
            || try_version(HKEY_LOCAL_MACHINE, 0, digit, L"-64")
            || try_version(HKEY_CURRENT_USER, 0, digit, L"-32")
            || try_version(HKEY_LOCAL_MACHINE, RRF_SUBKEY_WOW6432KEY, digit, L"-32")) return 1;
    }
    static W base[CAP];
    DWORD size = CALL(GetEnvironmentVariableW)(L"LOCALAPPDATA", base, CAP);
    if (size && size < CAP - 80 && local_path(base)) {
        for (W digit = L'9'; digit >= L'0'; --digit) {
            if (installed_dir(base, L"\\Python\\pythoncore-3.1", digit, L"-64")
                || installed_dir(base, L"\\Python\\pythoncore-3.1", digit, L"")
                || installed_dir(base, L"\\Programs\\Python\\Python31", digit, L"")
                || installed_dir(base, L"\\Python\\pythoncore-3.1", digit, L"-32")
                || installed_dir(base, L"\\Programs\\Python\\Python31", digit, L"-32")) return 1;
        }
    }
    return 0;
}

void folio_entry(void)
{
    DWORD length = CALL(GetModuleFileNameW)(0, folder, CAP);
    if (!length || length >= CAP || !local_path(folder)) {
        fail(L"Распакуйте Фолио в отдельную папку на локальном диске и запустите снова.");
        return;
    }
    while (length && folder[length-1] != L'\\') --length;
    folder[length] = 0;
    append(folder, L"app");
    append(script, folder);
    append(script, L"\\Folio.pyw");
    if (!exists(script, 0)) {
        fail(L"Не найден app\\Folio.pyw. Распакуйте весь архив и оставьте папку app рядом с Folio.exe.");
        return;
    }
    if (!launch()) {
        fail(L"Не удалось запустить Python 3.10 или новее.\n\n"
             L"Если Python установлен, откройте файл app\\Folio.pyw с помощью pythonw.exe. "
             L"Для работы Фолио нужен компонент Tcl/Tk.");
        return;
    }
    CALL(CloseHandle)(child.hThread);
    int failed = CALL(WaitForSingleObject)(child.hProcess, 20000) == WAIT_OBJECT_0
        && CALL(GetExitCodeProcess)(child.hProcess, &child_code) && child_code != 0;
    CALL(CloseHandle)(child.hProcess);
    if (failed) {
        fail(L"Фолио не смогло открыться. Проверьте, что архив полностью распакован, "
             L"а в Python включён компонент Tcl/Tk.");
        return;
    }
    CALL(ExitProcess)(0);
}
