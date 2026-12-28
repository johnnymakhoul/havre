# Setting up the Discord factory

The factory reads one Discord channel, turns bugs and feature requests into GitHub issues, and builds an issue as a **draft** pull request after an approver reacts with ✅.

Start in **watch mode**. Havre then lists what it would do and writes nothing to Discord or GitHub. Switch to live mode once its choices look right.

You need:

- a Discord server where you may add bots, and one text channel
- a GitHub repository, best a **private test repository** at first
- Havre running with `docker compose` and a working chat model
- for live mode only: an [E2B](https://e2b.dev) key and a Google Gemini key, because builds run there

## 1. Protect the Factory page

The page shows summaries of what is said in the channel. If `AUTH_SWITCHED_OFF=true`, everyone who can reach port 8080 can read it. Either set up login, or limit the port to your own computer in `docker-compose.yml`:

```yaml
    ports:
      - "127.0.0.1:8080:8080"
```

## 2. Tell the people in the channel

What is written in the channel is sent to your model provider, and in live mode summaries become GitHub issues. Say so in the channel topic before you start, for example:

> Havre reads this channel, sends messages to an AI model and creates GitHub issues from bugs and feature requests.

## 3. Create the Discord bot

1. Open the [Discord developer portal](https://discord.com/developers/applications), choose **New Application** and name it, for example "Havre".
2. On **Installation**, set the install link to **None** and save. On **Bot**, switch **Public Bot** off, so that nobody else can add it.
3. On **Bot**, under **Privileged Gateway Intents**, switch on **Message Content Intent** and save. The other two can stay off.
4. On **Bot**, choose **Reset Token** and copy the token. Discord shows it only once. Treat it like a password.
5. On **General Information**, copy the **Application ID**.
6. Put that ID into this link and open it to invite the bot. It asks only for *View Channels* and *Read Message History*, so in watch mode the bot is not able to write:

   ```text
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot&permissions=66560
   ```

7. If the channel is private, add the bot (or its role) in the channel's settings under **Permissions**.
8. In Discord's own settings, switch on **Developer Mode** (under **Advanced**). Then right-click the channel and choose **Copy Channel ID**, and right-click each approver and choose **Copy User ID**.

Approvers are named by user ID because names can be changed. An approver can start builds, which cost money, so keep the list short.

## 4. Create the GitHub App

1. On GitHub, open **Settings → Developer settings → GitHub Apps → New GitHub App**. For a repository of an organisation, start from the organisation's settings.
2. Enter a name and any homepage URL. Under **Webhook**, deselect **Active**.
3. Under **Repository permissions**, set **Contents**, **Issues** and **Pull requests** to **Read and write**. Leave everything else as it is. Havre deliberately has no *Workflows* permission, so it cannot change `.github/workflows`.
4. Choose **Only on this account** and create the App.
5. Note the **App ID** (a number, not the Client ID).
6. Under **Private keys**, choose **Generate a private key**. A `.pem` file is downloaded.
7. Choose **Install App**, then **Only select repositories**, and select the one repository.

Move the key into Havre's data folder, which is not in git or the image, and let only yourself read it. Use your file's real name:

```bash
mv ~/Downloads/your-app.private-key.pem havre-data/github-app.pem
```

```bash
chmod 600 havre-data/github-app.pem
```

On Linux, the container's user (ID 999) must be able to read the file: `sudo chown 999 havre-data/github-app.pem`. Docker Desktop on a Mac does not need this.

## 5. Configure Havre

Add this to `app/.env`, without quotes or comments behind the values:

```dotenv
AGENTS_FACTORY=true
FACTORY_MODE=watch
DISCORD_BOT_TOKEN=the bot's token
DISCORD_CHANNEL_ID=123456789012345678
FACTORY_APPROVERS=234567890123456789,345678901234567890
FACTORY_REPO=owner/repository
GITHUB_APP_ID=123456
GITHUB_APP_PRIVATE_KEY_PATH=/app/data/github-app.pem
```

The key's path is the one **inside the container**, where `havre-data` is `/app/data`.

Optional settings:

| Setting | Default | Meaning |
|---|---|---|
| `FACTORY_QUIET_MINUTES` | `5` | How long the channel must be quiet before a conversation is evaluated |
| `FACTORY_INTAKE_MODEL` | the chat model | ID of a cheaper model from `config.yaml` for evaluating conversations |
| `FACTORY_MAX_ISSUES_PER_DAY` | `10` | Issues created in any 24 hours |
| `FACTORY_MAX_BUILDS_PER_DAY` | `5` | Builds started in any 24 hours |
| `FACTORY_ALLOW_PUBLIC_REPO` | `false` | Allow live mode with a public repository, which **publishes** summaries of the channel |

Recreate the container, because a plain restart does not read `app/.env` again:

```bash
docker compose up -d --force-recreate
```

## 6. Try watch mode

1. Open **Factory** in Havre's menu. It should say **Watch mode** and **Discord connected**. If not, it says what to fix.
2. Describe an invented bug in the channel, such as "The export button does nothing on the orders page, I expected a CSV file". You do not have to mention Havre.
3. Wait until the channel has been quiet for five minutes. The request then appears on the page as **Would create**. Expand it to read the issue text.
4. Also write something that is not a request. Nothing should appear for it.

Havre ignores everything written before its first connection. After an outage it catches up on the last 24 hours.

Leave it in watch mode for about a week and check what it finds, what it misses and what it gets wrong. Each quiet conversation costs one model call, or two if the first answer is unusable; there is no daily limit on these.

## 7. Go live

1. Check that `E2B_API_KEY` and `GOOGLE_API_KEY` are set in `app/.env`. **The coding agent gets the Google key inside its sandbox**, where text from an issue could mislead it into revealing the key. Havre uses this same key for everything it does with Gemini (it replaces `GEMINI_API_KEY` at startup). So use a key made only for Havre, with a budget and no access to anything else.
2. Open this link with your Application ID to let the bot write. It adds *Send Messages*, *Send Messages in Threads* and *Create Public Threads*:

   ```text
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot&permissions=309237713920
   ```

3. Set `FACTORY_MODE=live` and recreate the container as above. Requests found in watch mode are not created afterwards.

What happens then:

- Havre creates the issue and posts its link in a thread. If something essential is missing, it first asks one question there and waits up to 24 hours.
- ✅ from an approver **on Havre's message about the issue** starts a build. ❌ closes the issue.
- **Read the issue on GitHub before approving it.** It is what the coding agent will be told, and you can correct it first.
- A build ends in a draft pull request or a short reason why it failed. To try again, remove ✅ and add it again while Havre is connected.
- Havre never merges. Review the pull request like any other. Protect the default branch so that merging needs a review.

A build can take up to three hours. E2B's basic plan may end sandboxes after one hour, and longer builds then fail.

## Turning it off

Set `AGENTS_FACTORY=false` and recreate the container. Issues and pull requests stay on GitHub.

To cut access at once, without touching Havre, choose **Reset Token** for the Discord bot and suspend or uninstall the GitHub App. Do the same if the token or the key may have leaked: reset the token, or generate a new private key and delete the old one.

## If something is wrong

| The Factory page says | What to do |
|---|---|
| *(there is no Factory page in the menu)* | `AGENTS_FACTORY` is not `true`, or the container was not recreated |
| `… is not set` or `… must be …` | Correct that setting in `app/.env` and recreate the container |
| `GITHUB_APP_PRIVATE_KEY_PATH does not name a readable file` | Use the path inside the container, `/app/data/github-app.pem`, and check the file's owner |
| `GitHub rejected the App sign-in` | The App ID and the key belong to different Apps, or this computer's clock is wrong |
| `The GitHub App is not installed on …` | Install it on the repository, or correct `FACTORY_REPO` |
| `The GitHub App may not work on …` | Check the three permissions; after changing them, accept the change in the App's installation |
| `Discord rejected DISCORD_BOT_TOKEN` | Reset the token and use the new one |
| `Message Content Intent is off` | Switch it on (step 3) and recreate the container |
| `The bot cannot see the channel …` or `lacks permissions` | Invite the bot again and add it to the private channel, then recreate the container |
| `The repository is public …` | Havre only watches. Use a private repository, or allow it knowingly |

Problems with GitHub are tried again every minute. After fixing a Discord problem or a setting, recreate the container. Its log has the details:

```bash
docker compose logs --tail 100 havre
```
