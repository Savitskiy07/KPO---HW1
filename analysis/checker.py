import io
import re
import stat
import zipfile
import zlib
from pathlib import PurePosixPath

from common.models import Check
    

SOURCE_EXTENSIONS = {".cpp", ".cc", ".cxx"}
MAX_MEMBERS = 200
MAX_UNPACKED_BYTES = 25 * 1024 * 1024
MAX_MEMBER_BYTES = 2 * 1024 * 1024


def check(code: str, title: str, passed: bool, detail: str) -> Check:
    return Check(code=code, title=title, passed=passed, detail=detail)


def has_main(data: bytes) -> bool:
    text = data.decode("utf-8", errors="replace")
    text = re.sub(r"/\*.*?(?:\*/|$)|//[^\n]*", " ", text, flags=re.DOTALL)
    return re.search(r"\b(?:int|auto)\s+main\s*\(", text) is not None


def inspect_cpp(filename: str, data: bytes) -> list[Check]:
    checks = [check("non_empty", "Файл не пустой", bool(data), f"Размер: {len(data)} байт.")]
    if not data:
        return checks
    extension = PurePosixPath(filename).suffix.lower()
    supported = extension == ".zip" or extension in SOURCE_EXTENSIONS
    checks.append(check("format", "Поддерживаемый формат", supported, "Допустимы ZIP, CPP, CC и CXX."))
    if not supported:
        return checks
    if extension in SOURCE_EXTENSIONS:
        checks.append(check("entry_point", "Точка входа main", has_main(data), "Поиск объявления int main(...) или auto main(...)."))
        return checks
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            checks.append(check("zip_readable", "Архив открывается", True, f"Записей в архиве: {len(members)}."))
            bounded = (len(members) <= MAX_MEMBERS
                       and sum(item.file_size for item in members) <= MAX_UNPACKED_BYTES
                       and all(item.file_size <= MAX_MEMBER_BYTES for item in members))
            checks.append(check("zip_limits", "Размер распаковки ограничен", bounded,
                                "Не более 200 записей, 25 МБ суммарно и 2 МБ на файл."))
            if not bounded:
                return checks
            safe = all(safe_member(item) for item in members)
            checks.append(check("zip_paths", "Безопасная структура архива", safe,
                                "Абсолютные пути, переходы .., ссылки и шифрование запрещены."))
            if not safe:
                return checks
            files = {}
            for item in members:
                if not item.is_dir():
                    # Чтение ограничено даже при недостоверном размере в заголовке ZIP.
                    with archive.open(item) as stream:
                        content = stream.read(MAX_MEMBER_BYTES + 1)
                    if len(content) > MAX_MEMBER_BYTES:
                        checks.append(check("member_size", "Размер содержимого", False, "Файл превышает 2 МБ."))
                        return checks
                    files[PurePosixPath(item.filename.replace("\\", "/"))] = content
            cmake = any(path.name == "CMakeLists.txt" and content.strip() for path, content in files.items())
            sources = [content for path, content in files.items() if path.suffix.lower() in SOURCE_EXTENSIONS and content.strip()]
            checks.append(check("cmake", "Описание сборки CMake", bool(cmake), "Наличие непустого CMakeLists.txt в архиве."))
            checks.append(check("sources", "Исходники C++", bool(sources), f"Непустых исходников: {len(sources)}."))
            checks.append(check("entry_point", "Точка входа main", any(has_main(item) for item in sources),
                                "Поиск объявления main в исходниках C++."))
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError, zlib.error):
        checks.append(check("zip_integrity", "Целостность архива", False, "ZIP повреждён либо использует неподдерживаемый метод сжатия."))
    return checks


def safe_member(item: zipfile.ZipInfo) -> bool:
    path = PurePosixPath(item.filename.replace("\\", "/"))
    return (not path.is_absolute() and ".." not in path.parts
            and all(":" not in part for part in path.parts)
            and len(item.filename) <= 240
            and not stat.S_ISLNK(item.external_attr >> 16)
            and not item.flag_bits & 1)
