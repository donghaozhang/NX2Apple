# Plain split RomFS import for the Mac host

Run from the root of a synced NX2Apple checkout. Keep builds outside Git. The importer reads an unencrypted ZIP with a single plain split image and a matching ExeFS. It never starts a program from the archive.

```sh
python3 tools/engine.py sync
python3 tools/o2n_import.py /path/to/input.zip /external/fresh_build
python3 engine/scripts/build_ipa_from_nsp.py /external/fresh_build --platform mac --progress lines --no-fetch-cheats --seen-shaders
```

Use the existing launcher build environment for the last command. For a ZIP with more than one game, add `--game <folder>` to the import command. Use the build command alone on subsequent runs. It prints a launch command on success. The engine keeps saves under `fresh_build/run/save`.

## Supported input

- One `games/<folder>/updates/<version>/romfs.o2n-image/` containing consecutive decimal parts starting at 0. The first 80 bytes are the plain RomFS header, and the last table ends at the end of the last part.
- A sibling `exefs/` containing at least `main` and `main.npdm`. Only recognized module names are copied. Use trusted software you own.
- The reader checks ZIP CRCs on consumed entries, directory links, names, bounds, reachability and ordering. The stock engine checks the finished index. A new output directory is required. The destination filesystem must support large files and hard links.
- The converter streams the parts once into a temporary file, keeps absolute payload offsets, and rewrites the two metadata areas in the temporary copy. It does not unpack each resource into the host filesystem. Only validated output is published.
- Platform-specific loaders, settings, patches, movie overlays, prepared shader caches, forwarders and saves are not imported. A modified data set can behave differently from a standard dump. The optional seen-shaders mode shortens the first build. It may leave visual gaps outside previously observed areas.
- This tool is a CLI entry point for the existing-build workflow. The desktop ZIP picker has not changed. No game files belong in the checkout.

## Tests

```sh
python3 -B -m unittest discover -s tools/tests -p test_o2n_import.py -v
```
