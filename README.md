<img src="babybuddy/static_src/logo/icon.png" height="120" align="left" alt="">

# LittleYears

[![License](https://img.shields.io/badge/License-BSD%202--Clause-orange.svg)](https://opensource.org/licenses/BSD-2-Clause)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)

**Every little moment matters.**

LittleYears is a self-hosted parenting companion built on
[Baby Buddy](https://github.com/babybuddy/babybuddy). It is designed to grow
alongside a family, bringing daily tracking, customizable routines, caregiver
coordination and childhood memories into one private place. Your family, your
data.

No subscriptions, advertisements, telemetry or required cloud account. Every
integration is optional and disabled until you turn it on.

## Status

LittleYears is under active development. The table below lists what is in this
repository today; anything not marked **shipped** should not be relied on.

| Area                                                   | Status  |
| ------------------------------------------------------ | ------- |
| Baby Buddy activity tracking, timers, charts, API      | shipped |
| Baby Buddy webhooks and Home Assistant support         | shipped |
| Docker image and Compose file                          | shipped |
| Background worker (`manage.py run_worker`)             | shipped |
| Today screen, history timeline, new navigation         | planned |
| Custom trackers                                        | planned |
| Household roles, scoped and temporary caregiver access | planned |
| Routines, tasks, automation rules, handovers           | planned |
| Offline logging (PWA)                                  | planned |
| Food, allergen and medication records                  | planned |
| Inventory, barcode lookup and recall matching          | planned |
| Memories and yearbooks                                 | planned |
| Insights, growth references and reports                | planned |

## Quick start with Docker

```shell
git clone https://github.com/itsbryanman/LittleYears.git
cd LittleYears
cp .env.example .env
# Edit .env: set SECRET_KEY (see the comment in the file) and ALLOWED_HOSTS.
docker compose up -d
docker compose exec web python manage.py createsuperuser
```

The site is then available on port 8000. Put it behind a reverse proxy with
HTTPS before exposing it beyond your home network; see
[docs/setup/proxy.md](docs/setup/proxy.md) and
[docs/setup/ssl.md](docs/setup/ssl.md).

The `worker` container runs background work (webhook delivery today; reminders
and routines as they land). LittleYears needs no outbound network access unless
you enable an integration that uses it.

## Coming from Baby Buddy

LittleYears keeps Baby Buddy's database schema, REST API routes and webhook
format. New features add tables rather than changing existing ones. Back up
your database and media before upgrading, and see
[docs/upgrade-from-baby-buddy.md](docs/upgrade-from-baby-buddy.md).

## Development

See [docs/contributing/development-environment.md](docs/contributing/development-environment.md).
In short: Python 3.10+, Node.js 24, `pipenv install --dev`, `npm install`, then
`gulp` to build assets and run the development server, and `gulp test` to run
the test suite.

## Documentation

Documentation lives in [`docs/`](docs/) and can be served locally with
`mkdocs serve`.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability.

## License and attribution

LittleYears is distributed under the [BSD 2-Clause License](LICENSE).

LittleYears is an independent fork of
[Baby Buddy](https://github.com/babybuddy/babybuddy), created by Christopher
Charbonneau Wells and developed by Baby Buddy's contributors. Their copyright
notice is retained in [LICENSE](LICENSE), and the full upstream history is
kept in this repository. LittleYears is not affiliated with or endorsed by the
Baby Buddy project. If you only need activity tracking, consider using and
supporting [Baby Buddy](https://github.com/babybuddy/babybuddy) directly.

Translations inherited from Baby Buddy were contributed by its translators.
