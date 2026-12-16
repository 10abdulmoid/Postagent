# LinkedIn Post Agent

![Python](https://img.shields.io/badge/Python-3.11+-blue?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-003B57?style=for-the-badge&logo=sqlite&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)
![Stars](https://img.shields.io/github/stars/10abdulmoid/Postagent?style=for-the-badge&color=gold)
![Forks](https://img.shields.io/github/forks/10abdulmoid/Postagent?style=for-the-badge&color=orange)
![Issues](https://img.shields.io/github/issues/10abdulmoid/Postagent?style=for-the-badge&color=red)
![PRs Welcome](https://img.shields.io/badge/PRs-Welcome-brightgreen?style=for-the-badge)

A human-in-the-loop autonomous agent that collects tech articles from RSS feeds, generates LinkedIn-ready post drafts, and posts to LinkedIn via the official API **only after manual approval**.

<img width="960" height="540" alt="Untitled design (11)" src="https://github.com/user-attachments/assets/e4e62ad5-0f96-4d0f-9403-2b7ff9a0dae1" />

## Features

- 👥 **Multi-user**: Anyone can sign in with LinkedIn; each person has their own drafts, feeds and API key
- 🔄 **Automated RSS Feed Monitoring**: Polls each user's feeds on a schedule
- 🤖 **AI-Powered Draft Generation**: Writes posts with the user's own free Groq API key (any OpenAI-compatible provider works)
- 👁️ **Human-in-the-Loop**: Requires manual approval before posting
- 🔐 **Official LinkedIn API**: Uses OAuth 2.0 / OpenID Connect and UGC Posts API (no scraping)
- 🗄️ **Postgres or SQLite**: Neon Postgres in production (`DATABASE_URL`), a local SQLite file otherwise
- 📅 **Background Scheduler**: APScheduler for automated feed polling
- 🧪 **Tested**: Unit tests with pytest
- 🐳 **Docker Support**: Containerized deployment ready

## Tech Stack

- **Python**: 3.11+
- **Web Framework**: FastAPI + Jinja2 templates
- **Scheduler**: APScheduler
- **Database**: Postgres (Neon) in production, SQLite for local development
- **HTTP**: requests
- **RSS Parsing**: feedparser
- **Testing**: pytest

## Project Structure

```
linkedin-post-agent/
├── README.md
├── .env.example
├── .gitignore
├── pyproject.toml
├── Dockerfile
├── docker-compose.yml
├── data/                     # Database (created at runtime)
├── src/
│   └── linkedin_agent/
│       ├── __init__.py
│       ├── main.py           # FastAPI application
│       ├── config.py         # Configuration management
│       ├── db.py             # Database operations
│       ├── models.py         # Data models
│       ├── scheduler.py      # Background scheduler
│       ├── feeds/            # RSS feed parsing
│       ├── drafting/         # Post generation
│       ├── linkedin/         # LinkedIn API integration
│       ├── web/              # Web UI routes & templates
│       └── utils/            # Utility functions
└── tests/                    # Unit tests
```

## Setup

### Prerequisites

1. **Python 3.11+** installed
2. **LinkedIn Developer App** (one for the whole site)
   - Create an app at: https://www.linkedin.com/developers/apps
   - Add the products **Sign In with LinkedIn using OpenID Connect** and **Share on LinkedIn**
   - Add redirect URI: `http://localhost:8000/oauth/linkedin/callback` (and your public URL's `/oauth/linkedin/callback` when deployed)
3. **Users bring their own AI key**: each user gets a free key at https://console.groq.com/keys and pastes it in Settings. The server needs no AI key.

### Installation

1. **Clone or download the project**:
   ```bash
   cd linkedin-post-agent
   ```

2. **Create virtual environment**:
   ```bash
   python3 -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```

3. **Install dependencies**:
   ```bash
   pip install -e .
   ```

   Or for development with testing tools:
   ```bash
   pip install -e ".[dev]"
   ```

4. **Configure environment variables**:
   ```bash
   cp .env.example .env
   ```

   Edit `.env` with your settings:
   ```bash
   # development locally; leave unset (= production) on the server
   APP_ENV=development

   # Required: signs sessions (32+ characters in production)
   # python -c "import secrets; print(secrets.token_urlsafe(48))"
   SECRET_KEY=...

   # Required in production: encrypts users' LinkedIn tokens and AI keys
   # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ENCRYPTION_KEY=...

   # LinkedIn OAuth credentials from your LinkedIn Developer App
   LINKEDIN_CLIENT_ID=your_client_id_here
   LINKEDIN_CLIENT_SECRET=your_client_secret_here
   LINKEDIN_REDIRECT_URI=http://localhost:8000/oauth/linkedin/callback
   LINKEDIN_SCOPES=openid profile email w_member_social

   # How often every user's feeds are polled (in seconds)
   POLL_SECONDS=1800

   # Database: Neon connection string in production; empty = local SQLite at DB_PATH
   DATABASE_URL=
   DB_PATH=./data/agent.db

   # AI provider: any OpenAI-compatible endpoint (users supply their own keys)
   AI_BASE_URL=https://api.groq.com/openai/v1
   AI_MODEL=openai/gpt-oss-120b
   ```

   Keep `SECRET_KEY` and `ENCRYPTION_KEY` stable. Changing `SECRET_KEY` signs everyone out. Losing `ENCRYPTION_KEY` makes stored LinkedIn tokens and AI keys unreadable (users sign in and re-enter their key). To rotate `ENCRYPTION_KEY`, set `NEW_KEY,OLD_KEY`, restart (the app re-encrypts every row at startup, or run `python -m linkedin_agent.migrate_secrets`), then remove `OLD_KEY`.

## Usage

### Running Locally

1. **Start the application**:
   ```bash
   uvicorn linkedin_agent.main:app --reload
   ```

   The app will be available at: http://localhost:8000

2. **Follow the "Happy Path" workflow**:

   **Step 1: Sign in with LinkedIn**
   - Navigate to http://localhost:8000
   - Click "Sign in with LinkedIn" (your LinkedIn account is your Postagent account)
   - Authorize the application

   **Step 2: Add your AI key**
   - Open Settings, paste your free Groq key (`gsk_...`) and save
   - Without a key, drafts use a basic template

   **Step 3: Add feeds or articles**
   - Add RSS feeds or paste an article link on the home page
   - Click "Generate New Drafts" to poll your feeds now

   **Step 4: Review Drafts**
   - Navigate to "Pending Drafts" or http://localhost:8000/drafts?status=PENDING
   - Review each generated post

   **Step 5: Approve & Post**
   - Click "✓ Approve & Post" on any draft you want to publish
   - Confirm the action
   - The post will be published to your LinkedIn profile

3. **Automatic polling**:
   - Once started, the app automatically polls every user's feeds every `POLL_SECONDS`
   - New drafts are created automatically
   - You still need to manually approve each post

### Running with Docker

1. **Build and start**:
   ```bash
   docker-compose up -d
   ```

2. **Access the app**:
   - Open http://localhost:8000

3. **Stop the app**:
   ```bash
   docker-compose down
   ```

### Production database (Neon)

User data must survive restarts, and free hosts like Render wipe their disk. Use a free Neon Postgres database:

1. Create a project at https://neon.tech
2. Copy the connection string from **Connect** (it looks like `postgresql://user:password@ep-xxxx.neon.tech/neondb?sslmode=require`)
3. Set it as the `DATABASE_URL` environment variable on your host

Tables are created automatically on first start. The connection string contains the database password: keep it in the host's environment settings, never in git.

## Running Tests

```bash
pytest
```

The end-to-end tests also run against Postgres when `TEST_DATABASE_URL` points at a disposable database (its tables are truncated).

Run with coverage:
```bash
pytest --cov=linkedin_agent --cov-report=html
```

## LinkedIn API Details

### OAuth 2.0 Authorization Code Flow

1. **Authorization Request**: User clicks "Login" → redirected to LinkedIn
   - Endpoint: `https://www.linkedin.com/oauth/v2/authorization`
   - Parameters: `response_type=code`, `client_id`, `redirect_uri`, `scope`, `state`

2. **Token Exchange**: LinkedIn redirects back with `code` → exchange for `access_token`
   - Endpoint: `https://www.linkedin.com/oauth/v2/accessToken`
   - Method: POST with `grant_type=authorization_code`

3. **User Info**: Identify the member (creates or updates their Postagent account)
   - Endpoint: `https://api.linkedin.com/v2/userinfo` (OpenID Connect)
   - Requires: `openid profile` scopes (`email` adds the email address)

### Posting via UGC Posts API

- **Endpoint**: `https://api.linkedin.com/v2/ugcPosts`
- **Method**: POST
- **Headers**:
  - `Authorization: Bearer {access_token}`
  - `X-Restli-Protocol-Version: 2.0.0`
  - `Content-Type: application/json`

- **Payload Structure**:
  ```json
  {
    "author": "urn:li:person:XXXX",
    "lifecycleState": "PUBLISHED",
    "specificContent": {
      "com.linkedin.ugc.ShareContent": {
        "shareCommentary": { "text": "Your post text here" },
        "shareMediaCategory": "NONE"
      }
    },
    "visibility": {
      "com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"
    }
  }
  ```

### Required Permissions

- **openid, profile** (REQUIRED): Sign in and identify the member
- **email** (OPTIONAL): Show the member's email
- **w_member_social** (REQUIRED): Post on behalf of the member

## Draft Generation

When the user has saved an API key, posts are written by the AI model (`AI_MODEL`, Groq by default) from the article's content. Without a key, or if the AI call fails, a template is used:
- **Title**: Used as the hook/headline
- **Takeaways**: 2-4 bullet points from article summary
- **Link**: Direct link to the article
- **Hashtags**: 3-6 relevant hashtags (customizable in code)

**Rules**:
- Maximum 3000 characters (LinkedIn limit)
- No empty posts
- URLs normalized to prevent duplicates
- Tracking parameters removed

## Security & Safety

- ✅ **Human approval required**: No automatic posting without explicit user action
- ✅ **Per-user isolation**: Every draft, feed and key is scoped to the signed-in user
- ✅ **Signed session cookies**: HttpOnly, SameSite=Lax, 14-day expiry, always Secure in production
- ✅ **CSRF protection**: single-use OAuth `state` plus a per-session token on every form
- ✅ **Encrypted secrets**: LinkedIn tokens and AI keys are encrypted with `ENCRYPTION_KEY` (Fernet); keys are shown only as their last 4 characters
- ✅ **No internal fetches**: every article and feed fetch re-checks each address it connects to (including redirects), with timeouts and size limits
- ✅ **Rate limits and caps**: on sign-in, adding articles and feeds, polling and posting; per-user caps on feeds and pending drafts
- ✅ **Secrets kept out of logs**: keys, tokens and connection-string passwords are redacted from every log line
- ✅ **Hardened responses**: security headers, no API docs endpoints, no stack traces shown to users
- ✅ **Account deletion**: Settings → Delete my account removes all of a user's data and revokes the LinkedIn token

## Database Schema

### `users` table
- `id`: Primary key
- `linkedin_sub`: LinkedIn member id (unique)
- `name`, `email`, `picture_url`: From LinkedIn
- `person_urn`, `access_token`, `token_expires_at`: Used to post as this member
- `groq_key_encrypted`: The user's encrypted AI key (nullable)

### `feeds` table
- `user_id`, `url` (unique per user)

### `drafts` table
- `id`: Primary key (autoincrement)
- `user_id`: Owner
- `title`: Article title
- `url`: Normalized article URL (unique per user)
- `summary`: Article summary
- `post_text`: Generated LinkedIn post text
- `status`: PENDING, POSTED, or FAILED
- `created_at`: Unix timestamp
- `posted_at`: Unix timestamp (nullable)
- `linkedin_response`: API response text (nullable)

### `posted` table
- `user_id`, `url`: Primary key
- `posted_at`: Unix timestamp

The same tables are used on Postgres and SQLite. SQLite databases from the single-user version are migrated on startup: the old `drafts`, `posted` and `tokens` tables are renamed to `*_legacy` (kept, not deleted).

## Troubleshooting

### "Could not read your LinkedIn profile"
- Add the **Sign In with LinkedIn using OpenID Connect** product to your LinkedIn app
- Make sure `LINKEDIN_SCOPES` includes `openid profile`

### Signed out unexpectedly
- LinkedIn tokens last about 60 days; sign in again to renew

### "The API key was rejected"
- Copy the whole key from https://console.groq.com/keys and paste it again in Settings

### "Failed to post"
- Check LinkedIn API status
- Verify `w_member_social` permission is granted
- Check logs for detailed error messages

### No feeds appearing
- Add feeds on the home page (each user has their own)
- Check feed URLs are valid and publicly accessible
- Review application logs for feed parsing errors

## Development

### Code Style

```bash
# Format code
black src/ tests/

# Lint
ruff check src/ tests/
```

### Adding New Features

- **New feed sources**: Add parsers in `src/linkedin_agent/feeds/`
- **Custom draft templates**: Modify `src/linkedin_agent/drafting/generator.py`
- **UI changes**: Edit Jinja2 templates in `src/linkedin_agent/web/templates/`

## License

This project is provided as-is for educational and personal use.

## Disclaimer

This tool interacts with LinkedIn's official API. Ensure compliance with:
- LinkedIn's Terms of Service
- LinkedIn API Terms of Use
- Your organization's social media policies

**Use responsibly and always review posts before publishing.**

## Support

For issues or questions:
1. Check application logs for detailed error messages
2. Verify environment configuration
3. Ensure LinkedIn OAuth app is properly configured
4. Review LinkedIn API documentation: https://docs.microsoft.com/en-us/linkedin/

---

Built with ❤️ using FastAPI and the LinkedIn Official API
-Abdul Moid