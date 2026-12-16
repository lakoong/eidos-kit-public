# Harness quality upgrade fixtures

These payloads preserve the pre-quality-profile Harness bytes needed to reconstruct releases
1.9.1 and 1.9.2. They were captured before the 1.10.0 changes from the authenticated 1.9.1
installation and the 1.9.2 manager render. They contain kit-owned files only.

The test builder checks every historical Harness payload against its immutable release descriptor.
Unchanged files may come from the current render only when their hashes still match that descriptor.
The composed Eidos 3.4.0 payloads are independently checked against each prior descriptor as well.
Generic project-owned files provide the test project; no operational records or user conversations
are fixture inputs. Historical manifests are rebuilt with the exact prior managed file set, so the
upgrade tests exercise addition of the quality files rather than a version-string-only update.

The `.txt` files are historical payloads, not live documentation or executable test modules.
`shared/harness.py.txt` retains its rendered Eidos trust binding exactly.
`1.9.1/repository-layout.md.txt` preserves that release's older guide;
the 1.9.2 guide is reused only while its descriptor hash matches.
