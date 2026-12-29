"""Rebuild Folio.exe with Linux GCC, LLVM's Windows assembler, and GNU ld.
No Python packages, signing keys or network access required.
Run 'python3 build.py' from this directory.
"""
from pathlib import Path
import ctypes as C
import ctypes.util
import os
import re
import struct
import subprocess
import tempfile
import zlib

os.chdir(Path(__file__).resolve().parent)
VERSION = (1, 6, 0, 0)
IMPORTS = {
    "KERNEL32.dll": ("CloseHandle", "CreateProcessW", "ExitProcess", "GetEnvironmentVariableW",
                     "GetExitCodeProcess", "GetFileAttributesW", "GetModuleFileNameW", "WaitForSingleObject"),
    "ADVAPI32.dll": ("RegGetValueW",),
    "USER32.dll": ("MessageBoxW",)
}


def assemble(assembly, output):
    """Invoke LLVM's COFF assembler via its C API without requiring clang.exe."""
    ptr, string, size, integer = C.c_void_p, C.c_char_p, C.c_size_t, C.c_int
    lib = C.CDLL(C.util.find_library("LLVM-19") or C.util.find_library("LLVM-17"))

    def fn(name, ret, *types):
        call = getattr(lib, "LLVM" + name)
        call.argtypes = types
        call.restype = ret
        return call

    for component in ("TargetInfo", "Target", "TargetMC", "AsmPrinter", "AsmParser"):
        fn("InitializeX86" + component, None)()
    triple = b"x86_64-pc-windows-msvc"
    target, err = ptr(), string()
    if fn("GetTargetFromTriple", integer, string, C.POINTER(ptr), C.POINTER(string))(
            triple, C.byref(target), C.byref(err)):
        raise ValueError(err.value)
    machine = fn("CreateTargetMachine", ptr, ptr, string, string, string, integer, integer, integer)(
        target, triple, b"generic", b"", 2, 0, 0)
    module = fn("ModuleCreateWithName", ptr, string)(b"Folio")
    fn("SetTarget", None, ptr, string)(module, triple)
    data = assembly.encode()
    fn("SetModuleInlineAsm2", None, ptr, string, size)(module, data, len(data))
    if fn("TargetMachineEmitToFile", integer, ptr, ptr, string, integer, C.POINTER(string))(
            machine, module, os.fsencode(output), 1, C.byref(err)):
        raise ValueError(err.value)
    fn("DisposeModule", None, ptr)(module)
    fn("DisposeTargetMachine", None, ptr)(machine)


def win64_assembly(path):
    """Translate GCC section directives and add SEH records for fixed x64 frames."""
    subprocess.run([
        "gcc", "-m64", "-mabi=ms", "-Os", "-ffreestanding", "-mno-red-zone",
        "-maccumulate-outgoing-args", "-fpie", "-fshort-wchar", "-fno-ident",
        "-fno-asynchronous-unwind-tables", "-fno-stack-protector", "-fno-shrink-wrap",
        "-fno-reorder-blocks-and-partition", "-Wall", "-Wextra", "-Werror",
        "-S", "launcher.c", "-o", path], check=True)
    function = None
    for line in path.read_text().splitlines():
        text = line.strip()
        if text.startswith((".section\t.note", ".file", ".local")):
            continue
        if text.startswith(".section\t.rodata"):
            yield '.section .rdata,"dr"'
            continue
        if text.startswith(".type"):
            if "@function" in text:
                function = text.split()[1].rstrip(",")
                yield ".seh_proc " + function
                frame = False
            continue
        if text.startswith(".size"):
            if function:
                yield ".seh_endproc"
                function = None
            continue
        if text.startswith(".comm"):
            name, n, align = text.split()[1].split(",")
            yield f".bss\n.balign {align}\n{name}:\n.zero {n}"
            continue
        yield line.replace(".string\t", ".asciz\t")
        if function:
            if text.startswith("pushq"):
                assert not frame
                yield ".seh_pushreg " + text.split()[1]
            if match := re.match(r"subq\s+\$(\d+), %rsp$", text):
                assert not frame
                frame = True
                yield ".seh_stackalloc " + match.group(1)
                yield ".seh_endprologue"
            if text.startswith("call"):
                assert frame
    assert not function


def imports():
    """Standard Windows import descriptors and import address tables."""
    for n, (dll, funcs) in enumerate(IMPORTS.items()):
        yield '.section .idata$2,"dw"'
        yield f".rva lookup{n}\n.long 0,0\n.rva dll{n}\n.rva table{n}"
        yield '.section .idata$4,"dw"'
        yield f"lookup{n}:"
        for name in funcs:
            yield f".rva hint_{name}\n.long 0"
        yield ".quad 0"
        yield '.section .idata$5,"dw"'
        yield f"table{n}:"
        for name in funcs:
            yield f"__imp_{name}:\n.rva hint_{name}\n.long 0"
        yield ".quad 0"
        yield '.section .idata$6,"dw"'
        yield f'dll{n}:\n.asciz "{dll}"'
        for name in funcs:
            yield f'.balign 2\nhint_{name}:\n.short 0\n.asciz "{name}"'


def icon(size):
    """Two rounded horizontal strokes and a stem on a blue tile, aligned at 16 px."""
    def rounded(x, y, left, top, right, bottom, radius):
        dx = max(left + radius - x, 0, x - right + radius)
        dy = max(top + radius - y, 0, y - bottom + radius)
        return dx*dx + dy*dy <= radius*radius

    def pixel(x, y):
        if not rounded(x, y, 0, 0, 16, 16, 3.75):
            return (0, 0, 0, 0)
        if (rounded(x, y, 5, 3, 7, 13, 1)
                or rounded(x, y, 5, 3, 12.6, 5, 1)
                or rounded(x, y, 5, 7, 11, 9, 1)
                or 6 <= x <= 7.5 and 4 <= y <= 5):
            return (255, 255, 255, 255)
        # Interpolate #527CFF to #3154DB along the diagonal.
        t = (x + y) / 32
        return (round(82 - 33*t), round(124 - 40*t), round(255 - 36*t), 255)

    def chunk(key, data):
        return struct.pack(">I", len(data)) + key + data + struct.pack(">I", zlib.crc32(key+data))

    raw = bytearray()
    sub = 6 if size <= 64 else 3
    for y in range(size):
        raw.append(0)
        for x in range(size):
            samples = [pixel(16*(x+(i+.5)/sub)/size, 16*(y+(j+.5)/sub)/size)
                       for i in range(sub) for j in range(sub)]
            present = [s[:3] for s in samples if s[3]]
            raw.extend([round(sum(s)/len(s)) for s in zip(*present)] if present else [0, 0, 0])
            raw.append(round(255*len(present)/len(samples)))
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def version_info():
    """Windows Explorer file and product versions, with Russian display names."""
    def utf16(s):
        return (s + "\0").encode("utf-16-le")

    def block(key, value=b"", children=(), *, text=True):
        raw = bytearray(struct.pack("<HHH", 0, len(value) // (2 if text else 1),
                                    int(text)) + utf16(key))
        for member in (value, *children):
            raw.extend(b"\0" * (-len(raw) % 4))
            raw.extend(member)
        struct.pack_into("<H", raw, 0, len(raw))
        return bytes(raw)

    label = ".".join(map(str, VERSION[:3]))
    props = {"FileDescription": "Фолио", "FileVersion": label, "InternalName": "Folio",
             "OriginalFilename": "Folio.exe", "ProductName": "Фолио", "ProductVersion": label}
    strings = block("041904B0", children=[block(k, utf16(v)) for k, v in props.items()])
    string_info = block("StringFileInfo", children=[strings])
    table = block("Translation", struct.pack("<HH", 0x419, 1200), text=False)
    var_info = block("VarFileInfo", children=[table])
    major, minor, patch, build = VERSION
    version = (major << 16 | minor, patch << 16 | build)
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, *version, *version, 0x3F, 0,
                        0x40004, 1, 0, 0, 0)
    return block("VS_VERSION_INFO", fixed, [string_info, var_info], text=False)


def resources():
    images, entries = {}, []
    for index, size in enumerate((16, 20, 24, 32, 40, 48, 64, 96, 128, 256), 1):
        images[index] = icon(size)
        if size in (40, 64, 96):
            Path(f"Folio{size}.png").write_bytes(images[index])
        entries.append(struct.pack("<4BHHI", size % 256, size % 256, 0, 0, 1, 32, len(images[index])))
    hdr = struct.pack("<HHH", 0, 1, len(images))
    group = hdr + b"".join(entry + struct.pack("<H", i) for i, entry in enumerate(entries, 1))
    offset = len(hdr) + len(images) * 16
    ico = bytearray(hdr)
    for i, entry in enumerate(entries, 1):
        ico.extend(entry + struct.pack("<I", offset))
        offset += len(images[i])
    Path("Folio.ico").write_bytes(ico + b"".join(images.values()))
    manifest = b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity version="VERSION" processorArchitecture="amd64" name="Folio.LocalRAG" type="win32"/>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
    <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
  </requestedPrivileges></security></trustInfo>
  <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
    <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
  </windowsSettings></application>
</assembly>'''
    manifest = manifest.replace(b"VERSION", ".".join(map(str, VERSION)).encode("ascii"))
    data = {3: images, 14: {1: group}, 16: {1: version_info()}, 24: {1: manifest}}
    yield '.section .rsrc,"dr"'
    yield f'root:\n.long 0,0,0\n.short 0,{len(data)}'
    for kind in data:
        yield f".long {kind}, 0x80000000+(type{kind}-root)"
    for kind, group_data in data.items():
        yield f"type{kind}:\n.long 0,0,0\n.short 0,{len(group_data)}"
        for number in group_data:
            yield f".long {number}, 0x80000000+(item{kind}_{number}-root)"
        for number in group_data:
            key = f"{kind}_{number}"
            lang = 0x419 if kind == 16 else 0
            yield f"item{key}:\n.long 0,0,0\n.short 0,1\n.long {lang},entry{key}-root"
            yield f"entry{key}:\n.rva bytes{key}\n.long {len(group_data[number])},0,0"
    for kind, group_data in data.items():
        for number, buf in group_data.items():
            yield f".balign 4\nbytes{kind}_{number}:"
            for start in range(0, len(buf), 48):
                yield ".byte " + ",".join(map(str, buf[start:start+48]))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        source, obj = Path(tmp)/"launcher.s", Path(tmp)/"launcher.obj"
        code = "\n".join([*win64_assembly(source), *imports(), *resources(), ""])
        assemble(code, obj)
        subprocess.run(["ld", "-mi386pep", "--subsystem", "windows:6.1", "--entry", "folio_entry",
                        "--dynamicbase", "--high-entropy-va", "--nxcompat", "--tsaware",
                        "--enable-reloc-section", "--no-insert-timestamp", "-s", obj,
                        "-o", "Folio.exe"], check=True)
    dump = subprocess.check_output(["objdump", "-p", "Folio.exe"], text=True)
    assert "pei-x86-64" in dump and "Windows GUI" in dump
    assert {line.split()[-1] for line in dump.splitlines() if 'DLL Name:' in line} == set(IMPORTS)
    for library, functions in IMPORTS.items():
        for fn in functions:
            assert fn in dump
    print("Win64 GUI, imports verified.", Path("Folio.exe").stat().st_size, "bytes.")
