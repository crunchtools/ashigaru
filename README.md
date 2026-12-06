# ashigaru

Issues in, fixed bugs out. Ashigaru is the agents and scripts behind the fleet `ci.yml`'s `ai` and `write` jobs: they watch a repository's issues, sort bug-class work from feature work, and fix the bugs: it opens the pull request, answers the code review, and lets GitHub merge when the required checks pass. Feature requests are labeled and left for a maintainer. They run in the sdlc image with Claude Code, on a Claude subscription token.

Named for the *ashigaru* (足軽), the foot soldiers a daimyo sent into the field.

## Capabilities

1. **[Triage](docs/triage.md)**: every new issue is read against the code and labeled. Bug, documentation and performance issues go to the code agent; features wait for a person. An issue from someone without write access is labeled too, but is fixed only when a maintainer says so.
2. **[Code](docs/code.md)**: a `ready-to-code` issue becomes a pull request from `ashigaru/issue-N` with auto-merge on.
3. **[Fix](docs/fix.md)**: after each review of a pull request the code agent opened, every finding gets an answer in its thread and failed checks get fixed, for at most five rounds.
4. **[Release](docs/release.md)**: a repository that asks for it with a topic gets its merged work released: a release pull request from the changelog, then the tag and the GitHub Release, so a fix does not sit merged and unshipped.
5. **[Authority and limits](docs/authority.md)**: the job that runs the model holds no credential that can write; the job that writes runs no model. One organization variable stops everything.

## Quick Start

Organization, once:

- Create a GitHub App with repository permissions Contents, Issues and Pull requests set to read and write, install it on the organization, and store its private key as the secret `ASHIGARU_APP_KEY` and its client ID as the variable `ASHIGARU_CLIENT_ID` (`create-github-app-token` mints every token from the two).
- Run `claude setup-token` and store the result as the secret `CLAUDE_CODE_OAUTH_TOKEN`.
- Set the variable `ASHIGARU_ENABLED` to `true`.
- Require your CI and review checks in a branch ruleset the app cannot bypass, and allow auto-merge.

Each repository carries the fleet's `ci.yml`, written by sdlc's converter; the agents run where `CLAUDE_CODE_OAUTH_TOKEN` is in its `ai` environment. Details are in [docs/enrollment.md](docs/enrollment.md).

## Documentation

| Page | What it covers |
|------|----------------|
| [docs/triage.md](docs/triage.md) | Categories, the confidence threshold, which labels mean what |
| [docs/code.md](docs/code.md) | The two-job split, what is refused |
| [docs/fix.md](docs/fix.md) | What triggers a round, how findings are answered, the round limit |
| [docs/release.md](docs/release.md) | Turning releases on per repository, how the version is chosen and rewritten, the releases record |
| [docs/authority.md](docs/authority.md) | Who holds which credential, untrusted input, the switch and the caps |
| [docs/enrollment.md](docs/enrollment.md) | Organization setup, enrolling a repository, releasing |
| [docs/desk-cli.md](docs/desk-cli.md) | The `ashigaru` CLI: config, the shared command set, the Claude Code hooks |
| [docs/design/ashigaru-3.md](docs/design/ashigaru-3.md) | The Ashigaru 3.x design: the Desk, Josui dispatch, Exedore runners (#178) |

## RT intake

The Desk takes RT tickets from one queue (Professional) as it takes GitHub issues: a scrip POSTs
each ticket to `/webhook/rt`, and the hourly sweep reads the queue back. To install it on RT 6:

1. Write one random line (`openssl rand -hex 32`) to a file only RT's user can read, such as
   `/opt/rt/etc/ashigaru-webhook-secret`, and give the Desk the same secret as
   `ASHIGARU_WEBHOOK_SECRET_RT` (or `_FILE`). Set `$AshigaruWebhookSecretFile` (and, if the Desk is
   not at `https://ashigaru.crunchtools.com/webhook/rt`, `$AshigaruWebhookURL`) in RT_SiteConfig.pm
   when they differ from the defaults, and restart RT.
2. Admin > Scrips > Create: Description "Ashigaru Desk intake", Condition "User Defined", Action
   "User Defined", Template "Blank", Stage "TransactionCreate". Paste
   [deploy/rt-scrip-condition.pl](deploy/rt-scrip-condition.pl) as the custom condition,
   `return 1;` as the action preparation code, and [deploy/rt-scrip.pl](deploy/rt-scrip.pl) as the
   action commit code. Apply it to the Professional queue only.
3. Create an RT user for the Desk with SeeQueue, ShowTicket and ModifyTicket on Professional, mint
   it an auth token (RT::Authen::Token), and give the Desk `ASHIGARU_FORGE_TOKEN_RT` (or `_FILE`),
   `ASHIGARU_FORGE_URL_RT` (the address the Desk reaches RT's API at), `ASHIGARU_FORGE_LINK_URL_RT`
   (the public host ticket links point at, when that differs), `ASHIGARU_FORGE_ORG_RT=Professional`
   and `ASHIGARU_FORGE_AUTHORS_RT` (Scott's and Josui's addresses). [docs/desk-api.md](docs/desk-api.md) has what each does.

A delivery that fails is a warning in RT's log and never holds up the ticket.

## Web UI

The Desk serves a read-only board for Scott at `/ui`, through a WireGuard-only vhost that sets
`X-Ashigaru-Front` to the secret in `ASHIGARU_UI_FRONT_SECRET`. Without the setting, or without the
header, `/ui` answers 404. On the public name, behind Cloudflare Access, the Desk also checks the Access
token itself (`ASHIGARU_ACCESS_TEAM`, `ASHIGARU_ACCESS_AUD`, `ASHIGARU_ACCESS_HOST`) and answers 403
without a valid one. [docs/desk-api.md](docs/desk-api.md#web-ui) has the routes and the check.

## Development

A developer machine needs only `git`, `podman` and the sdlc entry point, `.sdlc/bin/sdlc`. Every
check runs from the gate image, `quay.io/crunchtools/sdlc`, the same one the hooks and CI use, so
this works on a seat behind the gateway (no Docker Hub, no distro mirrors).

```bash
.sdlc/bin/sdlc lint
.sdlc/bin/sdlc pytest
.sdlc/bin/sdlc workflow-lint
```

`pre-commit install` wires those checks into `git commit` and `git push`, where pre-commit is
installed; it is optional, since the same checks run by hand above.

## Credits

The design follows [Fullsend](https://github.com/fullsend-ai/fullsend): labels as the state, a triage gate that routes bugs to a code agent and parks features, and deterministic scripts that hold push and merge authority. The label names are theirs, so a repository can move between the two.

## License

AGPL-3.0-or-later
