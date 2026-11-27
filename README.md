# Baby Daybook for Home Assistant

English · [Русский](README.ru.md)

<img src="custom_components/baby_daybook/brand/icon.png" alt="" width="96" height="96">

Connect your Baby Daybook journal to Home Assistant. Each child you can access, including shared profiles, appears as a device with sensors, timer switches, and diaper buttons. The integration connects directly to Firebase.

## Install with HACS

Requires Home Assistant Core **2025.8.0 or later**.

1. Open the repository using the HACS button below. To add it manually, open **HACS → ⋮ → Custom repositories**, paste `https://github.com/TrueMemer/baby-daybook-ha`, and select **Integration**.
2. Open **Baby Daybook** in HACS and select **Download**. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Baby Daybook** and choose a sign-in method.

[![Open Baby Daybook in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=TrueMemer&repository=baby-daybook-ha&category=integration)

### Manual installation

Download the source archive from [Releases](https://github.com/TrueMemer/baby-daybook-ha/releases). Copy `custom_components/baby_daybook` into the matching path under your Home Assistant configuration directory. Restart Home Assistant and add **Baby Daybook** from the integrations page.

## Sign in with Google

1. In the integration setup, select **Sign in with Google** and open the link in your browser.
2. On the Google page, sign in with the account you already use in Baby Daybook.
3. After Google returns you to `https://baby-daybook-app.firebaseapp.com/__/auth/handler`, copy the full URL from the browser's address bar. The callback page may appear blank.
4. Paste the URL into **Full callback URL** in Home Assistant and submit the form. If the URL has expired or belongs to a different sign-in attempt, Home Assistant shows a fresh link.

Google handles your password and two-factor authentication. Firebase exchanges the one-time code for a session for your existing Baby Daybook account. Home Assistant saves the Firebase refresh token in its configuration and refreshes the session automatically. Treat backups of that configuration as sensitive. If access is revoked, Home Assistant asks you to reconnect the same account. [Firebase OAuth code exchange](https://docs.cloud.google.com/identity-platform/docs/reference/rest/v1/accounts/signInWithIdp).

You can also sign in with an email and password already linked to Baby Daybook or import a Firebase refresh token from an authenticated Baby Daybook session. The upstream SDK provides a command-line Apple sign-in that saves a Firebase refresh token. [Upstream sign-in documentation](https://github.com/kamilio/baby-daybook-sdk#sign-in).

## Entities and actions

- **Sensors** show the last feed, bottle, diaper change, sleep, and pumping times, along with the last bottle volume, temperature, weight, height, and head circumference. Daily totals include feeds, diaper changes, bottle and pumping volumes, and time asleep. Home Assistant uses its configured time zone to determine the start of each day.
- **Switches** start and stop sleep and breastfeeding timers. A paused timer stays on and reports `paused` in its `timer_state` attribute. Set the default breastfeeding side in the integration options.
- **Buttons** log a wet diaper, a dirty diaper, or both.
- **Refresh** happens every five minutes by default. Change the interval in the integration options. A write from Home Assistant requests fresh data immediately.

In **Developer tools → Actions**, select the child in the **Baby** field. In YAML, set `data.baby` to the Home Assistant device ID.

| Action | What it does |
| --- | --- |
| `baby_daybook.log_bottle` | Logs a bottle. Set `volume_ml` and optionally `group_id`, `start`, or `notes`. |
| `baby_daybook.log_diaper` | Logs a diaper change. Use `wet` and `dirty` to mark the diaper and optionally set `start` or `notes`. |
| `baby_daybook.log_activity` | Logs a point-in-time event by `activity_type`. Available fields depend on the type and include `volume_ml`, `temperature_c`, `amount` with `amount_unit`, and `reaction`. |
| `baby_daybook.timer` | Runs `start`, `stop`, `pause`, `resume`, or `switch_side`. The default `activity_type` is `sleeping`. For breastfeeding, set it to `breastfeeding` and choose `side` when needed. |
| `baby_daybook.get_activity_types` | Returns the built-in and custom activity types and group IDs for the selected child. Save the result to `response_variable` when calling the action from an automation. |

## Develop and test

Run these commands from the repository root with Python 3.13 or 3.14.

```sh
python -m pip install -r requirements-test.txt
python -m pytest -q
```

The tests exercise Home Assistant config flows, device and entity registries, and actions against a local Firebase fixture. A separate check with a Baby Daybook account verified Google sign-in, Firebase session renewal, and journal reads.

This unofficial integration uses the record and timer formats documented by [Kamil Jopek's Baby Daybook SDK](https://github.com/kamilio/baby-daybook-sdk/tree/ffcce56fbb6da62116c35c89e23efb9febe1b86d).
