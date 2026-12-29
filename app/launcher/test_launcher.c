/*
 * Exercise the launcher against in-process mock Win32 functions on x86_64 Linux.
 * No Windows calls, persistent changes, or real interpreter invocations.
 * gcc -Os -m64 -mabi=ms -fshort-wchar -mno-red-zone -ffreestanding -maccumulate-outgoing-args test_launcher.c -o test_launcher
 * ./test_launcher
 */
#include "launcher.c"
extern void __attribute__((sysv_abi,noreturn)) _exit(int);
#define CHECK(expr) do { if (!(expr)) _exit(__LINE__); } while(0)
#define BASE L"C:\\Users\\Тест & А\\Загрузки\\Фолио 1.6"
#define USER L"C:\\Users\\Тест & А\\AppData\\Local"
#define PY1 L"C:\\Program Files\\Python 3.12\\pythonw.exe"
#define PY2 USER L"\\Python\\pythoncore-3.14-64\\pythonw.exe"
#define PY3 USER L"\\Programs\\Python\\Python310\\pythonw.exe"
#define SCRIPT BASE L"\\app\\Folio.pyw"
#define MOCK(name) __typeof__(__imp_##name) __imp_##name = mock_##name

enum { REGISTRY, MANAGER, CLASSIC, SCRIPT_MISSING, PYTHON_MISSING, EARLY_ERROR, FAILED_START, UNC_PATH, LINK, MAX_PATH_TEST, COUNT };
static int scenario, errors, requests, closed, result;

static int same(const W *a, const W *b)
{
    while (*a && *a == *b) { ++a; ++b; }
    return *a == *b;
}

static DWORD copy(W *out, const W *value)
{
    DWORD i = 0;
    while (value[i]) { out[i] = value[i]; ++i; }
    out[i] = 0;
    return i;
}

static DWORD mock_GetModuleFileNameW(HANDLE module, W *out, DWORD size)
{
    CHECK(!module && size == CAP);
    if (scenario == UNC_PATH) return copy(out, L"\\\\server\\net\\Folio.exe");
    if (scenario == MAX_PATH_TEST) return CAP;
    return copy(out, BASE L"\\Folio.exe");
}
MOCK(GetModuleFileNameW);

static DWORD mock_GetEnvironmentVariableW(const W *name, W *out, DWORD size)
{
    CHECK(same(name, L"LOCALAPPDATA") && size == CAP);
    return copy(out, USER);
}
MOCK(GetEnvironmentVariableW);

static DWORD mock_GetFileAttributesW(const W *path)
{
    if (same(path, SCRIPT)) return scenario == SCRIPT_MISSING ? INVALID_FILE_ATTRIBUTES : 0;
    if (scenario == LINK && same(path, PY2)) return FILE_ATTRIBUTE_REPARSE_POINT;
    if ((scenario == MANAGER && same(path, PY2)) || (scenario == CLASSIC && same(path, PY3))
        || ((scenario == REGISTRY || scenario == EARLY_ERROR || scenario == FAILED_START)
            && same(path, PY1))) return 0;
    return INVALID_FILE_ATTRIBUTES;
}
MOCK(GetFileAttributesW);

static int mock_RegGetValueW(HKEY root, const W *key, const W *name, DWORD flags,
                             DWORD *type, void *data, DWORD *size)
{
    CHECK(!name && !type && (flags & RRF_RT_REG_SZ) && *size == sizeof(python));
    if (root == HKEY_CURRENT_USER && same(key, L"Software\\Python\\PythonCore\\3.12\\InstallPath")) {
        *size = 2 * (copy(data, L"C:\\Program Files\\Python 3.12\\") + 1);
        return 0;
    }
    return 2;
}
MOCK(RegGetValueW);

static BOOL mock_CreateProcessW(const W *exe, W *cmd, void *ps, void *ts,
                                BOOL inherit, DWORD flags, void *env, const W *dir,
                                STARTUPINFOW *si, PROCESS_INFORMATION *pi)
{
    ++requests;
    const W *expected = scenario == MANAGER ? PY2 : (scenario == CLASSIC ? PY3 : PY1);
    CHECK(same(exe, expected));
    CHECK(same(cmd, scenario == MANAGER ? L"\"" PY2 L"\" -E -s -B \"" SCRIPT L"\"" :
                    scenario == CLASSIC ? L"\"" PY3 L"\" -E -s -B \"" SCRIPT L"\"" :
                                         L"\"" PY1 L"\" -E -s -B \"" SCRIPT L"\""));
    CHECK(!ps && !ts && !inherit && flags == CREATE_NO_WINDOW && !env);
    CHECK(same(dir, BASE L"\\app") && si->cb == 104 && !si->flags && pi);
    pi->hThread = (HANDLE)1;
    pi->hProcess = (HANDLE)2;
    return scenario != FAILED_START;
}
MOCK(CreateProcessW);

static BOOL mock_CloseHandle(HANDLE object)
{
    ++closed;
    CHECK(object == (HANDLE)(long long)closed);
    return 1;
}
MOCK(CloseHandle);

static DWORD mock_WaitForSingleObject(HANDLE process, DWORD timeout)
{
    CHECK(process == (HANDLE)2 && timeout > 0);
    return scenario == REGISTRY ? 258 : WAIT_OBJECT_0;
}
MOCK(WaitForSingleObject);

static BOOL mock_GetExitCodeProcess(HANDLE process, DWORD *code)
{
    CHECK(process == (HANDLE)2 && scenario != REGISTRY);
    *code = scenario == EARLY_ERROR;
    return 1;
}
MOCK(GetExitCodeProcess);

static int mock_MessageBoxW(HANDLE window, const W *body, const W *caption, DWORD flags)
{
    CHECK(!window && *body && same(caption, L"Фолио") && flags == MB_ICONERROR);
    ++errors;
    return 1;
}
MOCK(MessageBoxW);

static void mock_ExitProcess(DWORD code) { result = (int)code; }
MOCK(ExitProcess);

int main(void)
{
    for (scenario = 0; scenario < COUNT; ++scenario) {
        errors = requests = closed = 0;
        result = -1;
        script[0] = 0;
        folio_entry();
        int success = scenario < SCRIPT_MISSING;
        CHECK(result == !success && errors == !success);
        CHECK(requests == (success || scenario == EARLY_ERROR || scenario == FAILED_START));
        CHECK(closed == ((success || scenario == EARLY_ERROR) ? 2 : 0));
    }
    return 0;
}
