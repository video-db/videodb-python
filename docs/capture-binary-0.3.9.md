# Capture 0.3.9 final artifact pins

Source: recorder `dev` commit `c60821ca1275e3611a75617c964b529a465d4d9f` (PR #95).
These replace every earlier 0.3.9 candidate, including `4f3f178` and `bc14be7`.
The final archives and checksum files are published at
`https://artifacts.videodb.io/capture/v0.3.9/`. All four public archive downloads
were verified against the hashes below. SDK branches remain local; no npm/PyPI
publication or merge was performed. Python wheels still require a separate build
and publication from these final artifacts.

| Archive | SHA256 |
| --- | --- |
| `capture-darwin-arm64.tar.gz` | `cba4846ab1abc857957e8319e8a0605ecf4f2b7d7f900bf91af76fa7f8d21ffb` |
| `capture-darwin-x64.tar.gz` | `a590b5c19e0f0aeb5520800bafa78f4abf0a6b007327da7b55cde509c6278481` |
| `capture-win32-x64.tar.gz` | `c9ca587a9b5b4738b6e7c3fe3dac934eb19fb17f1ff3bb62ded3ead851cd0317` |
| `capture-linux-x64.tar.gz` | `e48a2981716477ba296caac51afeb11c2328e6f9f07f941da60b2c54f2af2f03` |

Windows archive contents:

| File | SHA256 |
| --- | --- |
| `capture.exe` | `5acf1c4dc84cf299ee3fe321828e66cee39a8ebd5d82f83c76a3dee046b04786` |
| `recorder.dll` | `6cc5ad823a4d6b15aa3b8cadc89111aeb445c773c75d2a5dea1fb61e037847eb` |

Node uses the archive hashes in `package.json` and the runtime installer defaults.
Python pins `videodb-capture-bin==0.3.9`; that separately distributed package
supplies the binary. The archive hashes above record release provenance and are
not wheel hashes or pip integrity checks. Final wheels must be built from these
artifacts and published before installing the Python capture extra.
