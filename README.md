# shiba packages

The public package registry for [shiba](https://github.com/pafera/shibalang). `shibac`
uses it by default:

```sh
shibac search json
shibac add natsort
```

## Submit a package

1. Push your package to a public GitHub repository. Its `shiba.toml` needs a `description`
   and a `license`.
2. Run `shibac publish` in it and open the link that it prints.
3. Choose **Propose new file**, then **Create pull request**.

The pull request adds one file, `packages/<name>/<version>.toml`:

```toml
source = "https://github.com/you/your-package"
commit = "0123456789abcdef0123456789abcdef01234567"
path = "packages/left"    # only if the package is not at the top of the repository
owners = ["a-friend"]     # optional: others who may publish new versions
```

The checks fetch that commit, pack it as users will get it, and build and test it on
Linux. A person reviews the first version of each package. After that, a new version from
an owner is merged when the checks pass.

[Publishing a package](https://github.com/pafera/shibalang/blob/main/docs/publishing.md)
has the rules for names, versions and owners.

## Withdraw a version

Run `shibac yank <name> <version>`, open the link, and add the line `yanked = true`. No new
project picks that version. Projects whose `shiba.lock` names it keep working.

To report a harmful package, [open an issue](https://github.com/pafera/shiba-packages/issues),
or use **Report a vulnerability** on the Security tab if it should not be public yet.

## How it works

- `packages/` has one file for each version. This is the source of truth.
- `check.yml` tests a pull request. It has a read-only token and no secrets.
- `merge.yml` merges a new version if the pull request changes nothing else and its author
  owns the package. It never runs the pull request's code.
- `publish.yml` packs merged versions into the `site` branch, which GitHub Pages serves at
  <https://pafera.github.io/shiba-packages>. It never runs package code.
- `.shibac-commit` names the `shibac` commit that the workflows use.

Test the scripts with `python3 -m unittest discover -s scripts`.

## Licence

The files in this repository are under [GPL-3.0-or-later](LICENSE). Each package has the
licence that its own `shiba.toml` names.
