# Vortix Sports source

This repository publishes the first official installable Sports source for Vortix on Android TV and Android phones. Open **Sports → Sources → Install**. The original Vortix training-pitch clip is a functional test broadcast. It is not a live match. The four existing Sports servers remain separate.

## Change a catalog or repair a playback link

1. Edit `sports/v1/catalog.json` to add or update an event. Keep the event ID stable. A scheduled event can include UTC epoch milliseconds in `startsAtMs` and `endsAtMs`.
2. Provide `sports/v1/playback/<event-id>.json` with a media type (`mp4`, `hls`, or `dash`) and an authorized HTTPS URL. For an on-device broadcast choice, return `type: choice`, a title, and a list of label/URL pairs. Each option fetches one final playback descriptor in the same private session. See the training-pitch example for both shapes.
3. Run `python3 scripts/check_release.py`, commit the changed files together and push to `main`. On the TV, use **Sports → Sources → Refresh** to reload the schedule. Reopen the event or use **Try again** to fetch a repaired stream. GitHub's raw CDN can briefly serve a cached commit. Playing sessions keep their current source until reopened.

Catalog and playback responses are mutable HTTPS data. The signature on the source package authenticates its identity, endpoints and permitted domains. It does not sign each event or video. Whoever controls an approved endpoint can change the content served from that endpoint. Restrict repository write access accordingly.

## Change a source package

Edit `sports/package-source.json` to change the catalog endpoint, the playback base URL or the exact permitted hostnames. Increase `version` every time. The APK pins the public key corresponding to `sports/public.pem`. Sign the exact UTF-8 payload locally with the matching private key:

```sh
python3 scripts/sign_package.py sports/package-source.json sports/v1/package.json --key "/private/path/to/sports-v1.pem"
python3 scripts/check_release.py
```

Publish the manifest and signed envelope in the same commit. Each time the source opens, Vortix verifies the package and accepts a higher version. It falls back to the last verified package, or its bundled copy, when the registry cannot be reached. Catalogs and streams still require their endpoints to be online. To roll back a bad setting, publish the known-good configuration with a **higher** version. Key replacement requires a trusted APK release. Keep the private signing key backed up outside this repository. Never commit API credentials, cookies, private keys, or temporary viewer-specific URLs.

If a provider renames JSON fields, the optional signed `fields` object can repair the on-device catalog, broadcast-choice and playback parsers. For example, if `events` becomes `matches` and a media response now uses `mediaUrl`, put this object in the package payload, increment its version and sign again:

```json
{"fields":{"catalog":{"events":"matches"},"playback":{"url":"mediaUrl"}}}
```

Use one identifier per field. The package cannot provide an expression, JavaScript, or a new network permission through a mapping. The new field names take effect the next time the source opens.

## What GitHub hosts

GitHub hosts the signed package and public JSON responses. It cannot generate a new user-specific playback URL on an Android request. The optional HTTP service in [server](server/) demonstrates that part for your own media. After deploying a compatible HTTPS service, change the package’s endpoints, add its exact media hosts and publish a higher signed version. The registry can stay on GitHub when the admin panel takes over publication. Do not make an origin a generic proxy for arbitrary URLs.

## On-device isolation

The native client only contacts exact HTTPS domains authorized by the signed package. On GitHub's shared raw host it also checks the repository and directory. The player checks redirects, manifests and segment requests. Playback cookies are in memory, scoped to their issuing host and discarded at exit. No profile or app-login data is passed to a source.

A `choice` descriptor can change the steps a viewer sees within the supported one-choice flow. Its labels are rendered as escaped text in an offline WebView with no JavaScript, file/content access or native bridge. URLs and cookies stay in the private native session. V1 does not run downloaded JavaScript, automate DevTools, import external players’ cookies, or support arbitrary provider login pages. A new on-device capability requires an APK update. Built-in providers retain their existing implementations until explicitly migrated.
