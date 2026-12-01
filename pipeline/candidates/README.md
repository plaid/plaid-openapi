# SDK release candidates

The Node candidate workflow builds the Fern and legacy clients from this repository's public OpenAPI spec, runs their tests and installs the npm package in a clean consumer. A separate job signs a manifest containing the source commit, SDK base and SHA-256 digests of the package and Git patch.

Run **Generate a Node SDK candidate** on `master` to prepare a reviewable build. It proposes the next minor version when the SDK base and npm agree. Supply a different stable version if compatibility or release policy requires it. The build keeps the package and source patch available for opening a candidate PR for 14 days. Maintainers can enable automatic candidate builds for spec changes with the source repository variable `NODE_SDK_GENERATE=true`.

The receiving workflow verifies the GitHub attestation, candidate run, SDK base and both digests before staging the patch. It allows changes to generated sources, package version and approved release metadata. Review exported types, compatibility, release notes and npm version before merging a candidate. A change to generator versions, transport behavior or package controls requires an update to the corresponding generation policy.

Each candidate PR also carries its signed manifest and Sigstore bundle in `.github/sdk-candidate/`. After merge, verification uses these two files and Git history to reproduce the tested tree and the SHA-256 digest of the source patch. A review can finish after the temporary Actions artifacts expire.
