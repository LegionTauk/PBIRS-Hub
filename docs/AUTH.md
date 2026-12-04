# PBIRS Hub: sign-in, catalog and the "Sign-in and catalog" admin section

**English** · [Русский](AUTH.ru.md)

For hub administrators and for the Keycloak and AD teams. Limitations are listed at the end.

## 1. First sign-in and setup order

1. `bash install.sh` creates `.env` (database password, `HUB_SECRET_KEY`), builds and starts the hub, and at the
   end prints the login and temporary password of the first administrator **once**. The password is not stored
   anywhere: not in `.env`, not in logs; the database keeps only a PBKDF2-SHA256 hash (600,000 iterations).
2. Open `https://<hub>/login?local=1` and sign in. No session is issued until you set your own password. The new
   password must differ from the temporary one, be at least 12 characters, use 3 of 4 character classes, and not
   contain the login.
3. **Settings → Sign-in and catalog** opens. Recommended order:
   1. **CA certificates**: the root (and intermediate) certificate of your internal CA, if Keycloak or the domain
      controllers use internal certificates.
   2. **Active Directory**: controllers, service account, search bases. Click **Check** (you can include an
      employee's login and password), save, then click **Sync now** on the Overview.
   3. **Keycloak**: expand **What to configure in Keycloak** and give the Keycloak admins the client JSON or the
      instructions. When you get the client secret, fill it in, click **Check** and enable Keycloak.
   4. **Groups and roles**: the AD admin group, auditors, the MFA requirement, named administrators.
   5. **Employee photos**, then the hub connections: PBIRS, SQL, alerts, LLM.
4. Sign in through Keycloak or with a domain password. The local account stays as emergency access
   (`/login?local=1`). You can turn it off; the hub protects you from locking yourself out.

The local administrator login can be the same as the domain login (`BOOTSTRAP_ADMIN_LOGIN`, or a new account in
the admin UI). After the AD sync they are then the same person: same access grants, same photo.

## 2. Sign-in methods

| Method | When | Details |
|---|---|---|
| Keycloak (OIDC) | primary | Authorization Code + PKCE S256, confidential client, backend-for-frontend: tokens stay on the server (Redis), the browser gets an HttpOnly cookie. One-time `state` (10 min), `nonce`, signature check against JWKS (RS256/ES256/PS256), `iss`, `aud`, `exp`, 30 s leeway. Tokens are refreshed 30 s before expiry; if Keycloak refuses, the session ends. Sign-out goes through `end_session_endpoint` and returns to `/auth/signout-callback`. |
| Domain password (LDAP) | fallback | LDAPS or StartTLS only, with certificate and host name checks. An empty password is rejected before bind. The service account looks the user up; exactly one account must match, and a disabled account is refused. The account is re-checked every 15 min. If no DC answers, the user gets 503 "Domain controller unavailable, sign in another way", which does not count as a failed attempt. Password sign-in counts as no MFA. |
| Local accounts | first sign-in, contractors, emergency | Always hub administrators. PBKDF2-SHA256 and a security stamp: changing or removing the password ends earlier sessions; disabling the account ends sessions at once. |
| Personal tokens `hubp_` and agent tokens `huba_` | automation, pbix toolkit | Only the hash is stored; **a token never grants admin rights**. |

The sign-in page has one form: a login with a local password signs in as a local account, everything else goes to
AD. Brute force: 5 failures per login (configurable) and 20 per IP lock sign-in for 15 minutes; the message is
always the same. To unlock: **Local accounts → Brute-force protection**.

`/auth/login` goes straight to Keycloak when it is enabled, but checks discovery first. If Keycloak is down, the
user sees the sign-in page with a clear error and the other methods, not a redirect loop.

## 3. AD mirror and account matching

* Sync runs on a schedule (every 15 minutes by default) and with **Sync now**. It covers platform groups (by
  prefix or your own filter), **every group that appears in PBIRS permissions**, and their transitive members
  (`LDAP_MATCHING_RULE_IN_CHAIN`, or walking `member` for non-AD LDAP), and optionally all enabled users. One
  transaction; membership is rebuilt in full. The employee identifier is `objectGUID`.
* A Keycloak user is matched to AD by a claim (`preferred_username`, `email`, `upn` or a custom one) against an
  attribute (`sAMAccountName`, `userPrincipalName`, `mail`, `objectGUID`). Two matching accounts mean no match. A
  user disabled in AD is refused. A user not found gets no groups, or is refused when **Sign-in only with an AD
  account** is on.
* Group source for Keycloak sign-in: `ldap` (mirror only, **recommended**, needed for PBIRS permissions), `token`
  (the groups claim; a path `/A/B` becomes `B`; only groups with the prefix), or `merge`. `local:*` values from
  the token are dropped.

## 4. Roles

| Role | How it is assigned |
|---|---|
| Administrator | A local hub account; the AD admin group (unless **Administrators by AD group** is off); a named administrator |
| Auditor | The AD auditor group: the whole admin UI and monitoring, read-only |
| Analyst | An access grant in **Administration**: to an employee or an AD group, optionally limited to folders |

If **AD administrators need MFA** is on and an administrator signed in without MFA, they get ordinary user
rights and a **Sign in with MFA** banner (a new sign-in with `acr_values`). The event is audited
(`auth.admin_without_mfa`).

## 5. CA certificates

* One list for **all** outgoing TLS connections of the hub: Keycloak (discovery, JWKS, tokens), LDAPS/StartTLS,
  PBIRS REST, the LLM, SMTP, the webhook, photo downloads.
* Two sources: the package `certs/` folder (added to the container trust store at startup) and the admin UI field
  (paste PEM or upload `.crt/.pem/.cer`; several files are appended). For a DER file the admin UI suggests
  `openssl x509 -inform der -in ca.cer -out ca.pem`.
* Saving is refused (400) when there is no `BEGIN CERTIFICATE`, a private key was pasted, the PEM does not
  parse, or there are more than 20 certificates or 200 KB.
* The admin UI shows for each certificate: subject, issuer, validity, whether it is a CA, fingerprint; and marks
  "expired" and "expires in < 30 days".
* Server verification uses the system trust store + `certs/` + roots from the admin UI. **The host name is always
  verified**; "accept any certificate" is not supported. Changes apply without a restart.
* **Check** in the Keycloak, AD and CA certificates sections uses the certificates **from the form**, only for the
  duration of the check.

## 6. Employee photos

Sources by priority: Keycloak (the `picture` claim from the ID token, otherwise userinfo: an `https://` link,
`data:` or base64), then AD (`thumbnailPhoto`, `jpegPhoto`). The AD sync does not overwrite a Keycloak photo. If
the photo is removed in Keycloak, the AD one is used at the next sign-in; if AD has none either, the photo is
deleted.

An image is accepted only by its content (JPEG/PNG/GIF/WebP), up to 1 MB. Links are allowed only from approved
servers (empty means the Keycloak server only), without redirects, with a 10 s timeout. `/api/photos/<id>` is
served only to signed-in users, with `ETag`/304 and `CSP: default-src 'none'`; photos of users disabled in AD are
not served.

## 7. Changing settings: change log, safeguards, four eyes

* Values from the admin UI are stored in the database on top of `.env`. Secrets are encrypted (Fernet, key from
  `HUB_SECRET_KEY`), and the browser only gets a mask; saving the mask means "keep the current value". All
  processes pick up a change at once (a version in Redis; without Redis, the database is re-read every 10 s).
* Every change needs a reason (at least 5 characters). The log records old → new values (secrets masked), who and
  when. Any applied change can be rolled back.
* **Hard errors (400)**: no sign-in method enabled; `ldap://` without StartTLS; AD without controllers or a
  search base; Keycloak without an issuer or client id; an invalid PEM or a private key; values out of range
  (password < 8, lockout threshold < 3, …); a scheme or port in the photo server list; keys from `POLICY_LOCKED`.
* **Warnings (409)** with a **Save anyway** button (audited as `identity.forced`): the check of an enabled Keycloak
  or AD failed (when their settings or the CA certificates change); you are turning off the method you signed in
  with; you are not in the new admin group; "named administrators only" is on but there are none, or you are not
  one of them; MFA is required but Keycloak is off.
* `FOUR_EYES=true` (or the admin UI setting): weakening security (changing the IdP, controllers, search bases,
  filters, the admin group, turning off StartTLS or "Sign-in only with an AD account", relaxing limits, adding
  photo servers…) becomes a request that **another** administrator applies. A stale request is cancelled.

## 8. Emergency access (on the server)

```bash
docker compose exec api python -m app.manage set-password admin     # temporary password (creates the account)
echo 'My-Password-123' | docker compose exec -T api python -m app.manage set-password admin
docker compose exec api python -m app.manage identity-reset         # drop sign-in settings from the DB, back to .env
docker compose exec -T api python -m app.manage hash-password <<< 'password'
docker compose exec api python -m app.manage audit-verify           # verify the audit log chain
```

All commands work whatever the state of the sign-in settings, and all of them are audited.

## 9. What the Keycloak admins need to do

The admin UI has the ready-made instructions: **Keycloak → What to configure in Keycloak** (buttons **Client JSON
for import** and **Copy instructions**). In short:

| What | Value |
|---|---|
| Client | confidential, Standard flow only (no Implicit, Direct grants or Service accounts) |
| Valid redirect URIs | `https://<hub>/auth/callback` |
| Valid post logout redirect URIs | `https://<hub>/auth/signout-callback`, `https://<hub>/login` |
| Web origins, Root URL | `https://<hub>` |
| PKCE | S256 |
| Front channel logout | On |
| Audience mapper | for this client (otherwise `aud=account` and sign-in fails) |
| Group Membership mapper | claim `groups`, Full group path Off; needed only for `token`/`merge` |
| Login | `preferred_username` = sAMAccountName (LDAP federation) or a custom claim |
| Photo | a `picture` attribute in User profile (a link up to 255 characters) + a mapper; add the photo server to the approved servers |
| MFA | a flow that sets `acr`/`amr`, ACR to LoA mapping |

Hand over to the hub team: the realm URL, the client secret, the root CA certificate of Keycloak.

## 10. What the AD admins need to do

* A read-only service account without interactive sign-in, able to read `thumbnailPhoto`/`jpegPhoto` (the
  default).
* Groups `PBIRS-Hub-Admins` and `PBIRS-Hub-Auditors` (or your own with a prefix).
* LDAPS on 636 with a certificate **for the controller's DNS name**, several DCs.
* Hand over to the hub team: DC addresses, the service account DN and password, search bases, the root CA
  certificate of the DCs.

## 11. Check error messages

| Message | What to do |
|---|---|
| Server certificate is not trusted or issued for another name | Add the CA root in CA certificates (or `certs/`); use the DNS name from the certificate, not an IP |
| Server does not speak TLS on this port | Scheme and port: `https://`, `ldaps://…:636`, or `ldap://…:389` + StartTLS |
| Issuer mismatch: Keycloak returns … | The Issuer field must be exactly what Keycloak returns (the external realm URL); put the internal one in the internal address field |
| Client ID and secret: `invalid_client` | Wrong secret or client id; the secret is in Clients → Credentials |
| Keycloak sign-in error `token` | Usually the Audience mapper is missing (`aud=account`) or the server clock is off |
| Could not bind with the service account | The service account DN or password is wrong, or the account is locked |
| Platform groups: not found | Check the group search base, prefix or group filter |

## 12. Audit log

Append-only (in PostgreSQL a trigger forbids UPDATE/DELETE/TRUNCATE), with a hash chain
`hash = sha256(prev_hash || canonical JSON)`; the chain head is locked on write. The worker verifies the chain
daily (a break raises a critical alert). **Administration** has a **Verify chain** button and a CSV export
(protected against formula injection). Every entry carries a `request_id` (the `X-Request-ID` header).

## Not included, and why

* **Clustering (load balancers, several nodes, Patroni/Sentinel)**: the hub runs as a single Docker Compose node.
  It can be added if you need several instances.
* **Object ACLs with viewer…manager roles**: hub permissions come from PBIRS folder permissions (see
  [ARCHITECTURE.md](ARCHITECTURE.md), section 5).
* **Application groups with members**: access grants to employees and AD groups (Administration) and named
  administrators play that role.
* **Keycloak bearer tokens for integrations, API keys with scopes and IP limits**: the hub has personal tokens and
  agent tokens; tokens never grant admin rights.
* **Alembic migrations**: the schema is created at startup and new columns are added automatically.
* **End-to-end tests against a real Keycloak over HTTPS and Samba AD**: not built; Keycloak and AD are covered by
  mocks in the test suite, and the UI was checked in a browser on a fresh install.
