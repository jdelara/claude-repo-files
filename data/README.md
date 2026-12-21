# Replication database

Place the frozen database here with this exact name:

```text
data/mined.db
```

The database is not stored in Git because it is about 1.20 GB. 
It can be downloaded from [here](https://miso.es/claude-repo-files/mined.db).

- SHA-256: `29bca85a0b5a9d9cf953461b0c0e2c90f7b8cf6855623ceb6e06eb9be2cb8442`
- Observation interval: 14 July 2026 18:09:05 UTC to 23 July 2026 17:50:14 UTC
- SQLite library used for the reported analyses: 3.49.1

## Licensing and third-party material

The database structure, selection, and arrangement are licensed under the
Open Data Commons Attribution License 1.0. Original annotations and derived
research results created by the dataset authors are licensed under Creative
Commons Attribution 4.0 International.

The database also contains text copied from public GitHub repositories,
including `CLAUDE.md` files. That text remains the property of its original
authors and is governed by the license of its source repository. It is not
relicensed under ODC-By or CC BY by this replication package. A repository's
public visibility on GitHub should not be interpreted as a new license from
the dataset authors.

Read [DATA_LICENSE.md](../DATA_LICENSE.md) before redistributing or reusing the
database. The software license in [LICENSE](../LICENSE) applies to the Python
code, not to the collected repository text.

After downloading the file, run this command from the repository root:

```console
python scripts/verify_replication_data.py --db data/mined.db
```

The command checks the byte size, SHA-256 digest, schema, and principal row
counts. It opens the database read-only.

# Curated-subset database

The analyses of the curated subset (README sections K and L) also need:

```text
data/repo_context.db
```

It can be downloaded, zipped, from [here](https://miso.es/claude-repo-files/repo_context.zip)
(681 MB; 2.20 GB once extracted). The zip also contains a `README.txt`
describing the tables.

- `repo_context.zip` SHA-256: `24cbda0b4aa47f0d5d0983b462153cdfe385aef2c9bf347f124d9ef22ffbed81`
- `repo_context.db` SHA-256: `149c2ee5672bdba41103e04c0aee988fbf027673780cd7c06ea5d13184389263`
- Repositories: the 10,016 repositories of `mined.db` with at least 10 stars;
  the analyses keep the 8,794 that are not forks, archived or templates
- Snapshots: `july`, the commit that was current when the repository's files
  were mined; `head`, the latest commit, collected 16-18 December 2026
- SQLite library used for the reported analyses: 3.49.1

The same licensing terms as for `mined.db` apply. Verify it with:

```console
python scripts/verify_repo_context_data.py --db data/repo_context.db
```
