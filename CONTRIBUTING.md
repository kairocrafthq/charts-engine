# Contributing

Thank you for helping with the User Engine. Issues and pull requests are welcome.

## How a pull request gets in

This repository is published from the project's main repository: each release replaces its files with that
repository's copy. A pull request is therefore **not merged here on GitHub**. When we accept it:

1. A maintainer reviews it here, like any pull request (questions, changes).
2. The change is applied to the main repository with you as its co-author (a `Co-authored-by:` line with your name
   and the e-mail of your commit), tested with the rest of the project, and published here with the next update.
3. The pull request is closed with a link to the commit that carries it.

So your pull request shows as *closed*, not *merged*: that is expected, and the commit names you.

## Before you open one

- **Security problems: not here.** See [SECURITY.md](SECURITY.md) for the private report.
- For a larger change (a new feature, a new data source, a different design), open an issue first, so we can agree
  on the approach before you spend time on it.
- Keep a pull request to one change. Run the tests (README, "Development"):
  `python3 -m unittest discover -s tests -t .`, and the backtester's in its image if you changed it.
- New dependencies: pinned with their hashes in the lock files (README, "Development"), with their licence in
  [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). Licences must allow use under the Elastic License 2.0.
- English for code, comments and documentation.

## Licence of contributions

The engine is licensed under the [Elastic License 2.0](LICENSE). By opening a pull request you confirm that you
wrote the change (or have the right to submit it) and that it is licensed under the same licence as this repository.
Sign your commits off to say so (`git commit -s`, the [Developer Certificate of Origin](https://developercertificate.org/)).
