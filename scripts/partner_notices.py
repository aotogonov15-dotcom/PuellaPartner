"""Read version-matched Qt attribution records without unpacking the source trees."""
import json
from posixpath import dirname, join, normpath
import tarfile


def _texts(value):
    return [value] if isinstance(value, str) else value


def qt_notices(sources, destination):
    for module, path in sources.items():
        references = set()
        entries = []
        with tarfile.open(path, "r|xz") as archive:
            for member in archive:
                if not member.isfile():
                    continue
                name = member.name.split("/", 1)[-1]
                if name.startswith("LICENSES/") and name.endswith(".txt"):
                    references.add(name)
                if not (name.endswith("/qt_attribution.json") and name.startswith(("src/", "sources/"))):
                    continue
                records = json.loads(archive.extractfile(member).read(), strict=False)
                for item in records if isinstance(records, list) else [records]:
                    entries.append("\n".join(line for key in ("Name", "Version", "Homepage", "Copyright",
                                                               "License", "LicenseId")
                                             for line in _texts(item.get(key, []))))
                    for field in ("LicenseFile", "LicenseFiles", "CopyrightFile"):
                        for ref in _texts(item.get(field, [])):
                            references.add(normpath(join(dirname(name), ref)))
        with tarfile.open(path, "r|xz") as archive:
            for member in archive:
                name = member.name.split("/", 1)[-1]
                if name not in references:
                    continue
                data = archive.extractfile(member).read()
                if module == "qtbase" and name in {"LICENSES/LGPL-3.0-only.txt", "LICENSES/GPL-3.0-only.txt"}:
                    (destination / name.split("/")[-1]).write_bytes(data)
                entries.append(name + "\n\n" + data.decode("utf8", errors="replace"))
                references.remove(name)
        if references:
            raise ValueError(sorted(references))
        (destination / f"{module}.txt").write_text("\n\n-----\n\n".join(entries), "utf8")
    for name in ("LGPL-3.0-only.txt", "GPL-3.0-only.txt"):
        if not (destination / name).is_file():
            raise ValueError(name)
