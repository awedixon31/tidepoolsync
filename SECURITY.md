# Security policy

tidepoolsync handles Tidepool and Nightscout credentials and personal health data, so security
reports are taken seriously.

## Reporting a vulnerability

**Please don't open a public issue for security problems.** Report them privately through GitHub:
go to the repository's **Security** tab and choose **Report a vulnerability**. Include what you found,
how to reproduce it, and what an attacker could do with it.

You can expect an acknowledgement within a week. Once a fix is released, you'll be credited in the
changelog unless you'd rather not be.

## Supported versions

Only the latest release on the `main` branch gets security fixes.

## Keeping your own setup safe

- Never commit your `.env` file or paste your Tidepool password, Nightscout `API_SECRET` or access token
  into issues, logs or screenshots.
- On Heroku, keep secrets in config vars and don't add people to the app unless they need access:
  anyone on the app can read them and the logs.
- The optional status page is public to anyone with its link. It shows only sync health, but it
  does reveal roughly when your pump data last arrived.
