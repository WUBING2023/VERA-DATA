# Handling data and reporting issues

## Before using your own data

The quick start runs on synthetic inputs. Use a separate, trusted account and a read-only copy when evaluating a new source. Review a saved registration before opening it. A registration may refer to local files or a database alias. Do not load other people's database files, extensions, plans, pickles or model checkpoints without establishing their provenance.

- Keep the local workspace bound to loopback. The session address is private. End the session from the workspace or the Windows notification area.
- Select the minimum required columns and previews. A single row, a column name or an aggregate can reveal sensitive information. A result limit cannot anonymize it.
- Treat the MCP client and its language model as recipients. Review both before sharing a schema or allowing rows. Remove unused connections and stop their server processes.
- Check where a local model gateway forwards requests. Keep credentials in the host's protected environment. Never put credentials into a question, registration, log, notebook or commit.
- Keep research runners and scoring tools isolated from real data. Only run third-party tasks with permission, resource limits and a trusted evaluator. Do not point an experimental runner at a live organization's storage.

The examples exercise software controls with local identities. For deployment the host must provide identity, access controls, protected secrets, appropriate storage, audit retention and an approval process. Assess the specific application before allowing sensitive or regulated information. The local demo has no clinical role.

## Report a concern

Check the [repository security page](https://github.com/WUBING2023/VERA-DATA/security) for private reporting. If private reporting is unavailable, request a private contact from the maintainer without technical details. Never post a credential, session URL, personal record, security-sensitive reproduction or unredacted trace to a public issue.

For ordinary bugs use the [issue tracker](https://github.com/WUBING2023/VERA-DATA/issues) with the exact version, operating system, command and a minimal synthetic example. Include the expected result and what happened. If a credential has already been disclosed, revoke it through its issuer.

## Distribution

Use the [tagged release](https://github.com/WUBING2023/VERA-DATA/releases/tag/v0.10.0) and [check the hash](docs/reproduction.md#check-a-download). The Windows binary is unsigned. A checksum detects a difference from a listed artifact. It does not authenticate a publisher. The desktop package does not install a background updater.
