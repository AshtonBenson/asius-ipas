# Automated IPA source for AltStore Classic and Feather

Publish IPAs as GitHub Release assets. A GitHub Actions workflow reads all published releases and writes `repo.json` and `icons/` to `main`. No GitHub Pages, pip packages, or personal access token are needed. The macOS runner provides `codesign` and Xcode's `pngcrush`.

## Setup

1. Create a **public** GitHub repository with `main` as its default branch. Initialize it with a README if necessary.
2. Copy the contents of this template into the repository root, including the hidden `.github` directory. The two required files are `.github/workflows/update-repo.yml` and `scripts/generate_repo.py`. The tests are optional but recommended. Commit them to `main` before creating a release tag.
3. Open **Settings → Actions → General**. Enable Actions, and under **Workflow permissions** select **Read and write permissions**, if available, then Save. The workflow itself explicitly requests `contents: write`. Organization policy or branch rules can prevent direct pushes even with this permission; ensure the bot can push to `main` or adapt the workflow to use pull requests.
4. (Optional) Open **Settings → Secrets and variables → Actions → Variables**. Add `SOURCE_NAME`, `SOURCE_IDENTIFIER` and `DEVELOPER_NAME` to customize your source. Defaults are the repository name, `com.github.<owner>.<repo>` (lowercase), and `<owner> (publisher)` respectively. No secret needs to be added.
5. Open **Releases → Draft a new release**. Create or choose a tag, attach one or more `.ipa` files, and publish. Do not leave the release as a draft. Use apps you own or have permission to redistribute.
6. Go to **Actions → Update IPA source** to check the run. If required, select **Run workflow** on `main` to rebuild manually. The generator commits the catalog only when it changes.
7. Add this URL in Feather's Sources or AltStore Classic's Sources screen (replace OWNER and REPO):

   `https://raw.githubusercontent.com/OWNER/REPO/main/repo.json`

The source becomes usable once it has at least one valid app. Raw GitHub URLs may be cached briefly. A private repository is not supported for unauthenticated client downloads. This is not an AltStore PAL marketplace source.

## Behavior and limitations

- Fetches all pages of published releases and each release's assets, including prereleases, ignoring drafts and non-IPA files. An asset is downloaded by authenticated GitHub API request; the catalog stores its public browser download URL. Files are streamed to temporary storage, exact byte counts checked, and SHA-256 recorded. Only selected ZIP members are read; no IPA executable is run.
- One listing per case-sensitive bundle ID. Versions are ordered newest publication first, not semantic version order. Identical version/build pairs are deduplicated deterministically (first asset by name/ID within the newest release wins). If you want multiple variants simultaneously, give them different bundle IDs or version/build pairs.
- Reads binary or XML Info.plist, uses main app name, minimum OS, and builds modern `versions` plus legacy top-level fields. `developerName` is a publisher label by default, not verified author metadata; description comes from release notes or a generic label.
- Uses macOS `codesign` to extract entitlement names from the app and nested app/extension executables, and reads privacy descriptions from their plists. Permissions are a union across published versions (latest description wins). Localized-only usage descriptions, unusual signing formats or architecture-specific differences may need manual review. AltStore verifies permissions and can reject mismatches. No signing, decryption, or installation is performed.
- Prefers declared primary loose PNGs, largest first within matching candidates; normalizes CgBI PNGs with Apple's pngcrush. If no icon is found in the newest release it uses a usable older icon, then `icon-overrides/<bundleIdentifier>.png` if supplied, then a generated placeholder. Compiled-only Assets.car icons are not extracted. Generated `icons/` is managed by the script; stale PNGs are deleted.
- A failed download, corrupt IPA, or unexpected signing inspection error stops generation instead of committing a partial catalog. Each run rescans and redownloads all historical IPAs, so large repositories can run into runner time/storage or API limits. Concurrent workflow runs are serialized; a conflicting external push can still cause a safe non-fast-forward failure, in which case rerun manually.
- Release events published/edited/deleted/unpublished are subscribed to. Some asset-only changes may not emit a release event. If another workflow publishes using the default GITHUB_TOKEN, GitHub normally suppresses downstream release-triggered runs. Use manual dispatch, explicitly dispatch from the publisher, or use an appropriately scoped GitHub App/PAT for publication.

## Local testing

Python 3.12:

```sh
python -m unittest discover -s tests -v
```

The tests use synthetic IPA archives and mocked GitHub and codesign responses. A full live generation requires macOS with Xcode command-line tools, network access and a token with repository contents read access:

```sh
export GITHUB_REPOSITORY='OWNER/REPO'
export GITHUB_TOKEN='YOUR_TOKEN' # use a securely supplied token; do not commit it
python scripts/generate_repo.py
```

References: https://faq.altstore.io/developers/make-a-source ; https://docs.github.com/en/rest/releases/assets ; https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows ; https://developer.apple.com/library/archive/qa/qa1681/_index.html
