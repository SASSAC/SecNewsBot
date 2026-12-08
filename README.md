# SecNews Bot

SecNews Bot은 보안 뉴스, 공개 CVE, 개최 예정 CTF를 수집해 출처별 Discord 채널에 Embed로 전송합니다. SQLite에 수집 이력과 전송 상태를 보관합니다. 뉴스와 CVE는 첫 성공 수집을 기준으로 이후 신규 항목을 알립니다. CTFtime은 첫 수집부터 예정 대회를 알립니다.

## 수집 대상

| 출처 | 공식 수집 주소 또는 문서 | 기본 주기 |
| --- | --- | --- |
| SecurityWeek | [RSS](https://www.securityweek.com/feed/) | 5분 |
| BleepingComputer | [RSS](https://www.bleepingcomputer.com/feed/) | 5분 |
| The Hacker News | [공식 RSS](https://feeds.feedburner.com/TheHackersNews) | 10분 |
| 데일리시큐 | [전체기사 RSS](https://www.dailysecu.com/rss/allArticle.xml) | 10분 |
| 보안뉴스 | [전체기사 RSS](https://www.boannews.com/rss/allArticle.xml) | 10분 |
| CVE | [CVE List V5 증분](https://github.com/CVEProject/cvelistV5) | 5분 |
| CTFtime | [개최 예정 대회 RSS](https://ctftime.org/event/list/upcoming/rss/) | 60분 |

뉴스는 RSS와 Atom 피드가 반환한 유효 항목을 모두 처리합니다. 기사 본문 페이지에는 접속하지 않으며, 요약은 피드가 제공한 텍스트에서 기본 280자까지 사용합니다. BleepingComputer는 게시자 약관을 고려해 기본값을 제목과 링크로 설정했습니다. 서버에서 피드를 사용할 때 적용되는 게시자 약관을 확인하세요. [BleepingComputer 이용 약관](https://www.bleepingcomputer.com/terms-of-use/) · [데일리시큐 RSS 안내](https://www.dailysecu.com/rssIndex.html) · [보안뉴스 RSS 안내](https://www.boannews.com/rssIndex.html)

CVE는 GitHub REST API에서 `cves/delta.json` 변경 커밋만 찾습니다. 첫 수집에서는 최신 증분을 기준으로 삼습니다. 이후에는 DB에 저장한 커밋 다음부터 놓친 증분을 따라가고, 해당 커밋의 변경 JSON만 내려받습니다. 전체 저장소를 매번 내려받는 비용과 릴리스 ZIP이 발행될 때까지의 대기를 줄일 수 있습니다. 5분은 봇의 확인 주기이며 CVE List V5의 반영 시각에 따라 알림 시점이 달라집니다. [CVE List V5 다운로드 안내](https://github.com/CVEProject/cvelistV5#how-to-download-the-cve-list) · [GitHub 커밋 API](https://docs.github.com/en/rest/commits/commits?apiVersion=2022-11-28)

CTFtime은 예정 대회 페이지에 연결된 RSS로 시작·종료 시각, 대회 형식, 온·오프라인 여부, 홈페이지를 배포합니다. 봇은 이 피드에서 이벤트 URL의 회차 ID를 읽습니다. JSON API의 용도 제한을 고려해 RSS를 사용합니다. [CTFtime 예정 대회](https://ctftime.org/event/list/upcoming) · [CTFtime API 이용 안내](https://ctftime.org/api/)

## 기술 스택

- Python 3.14와 `sqlite3`를 사용합니다. 일반 설정은 표준 라이브러리 `tomllib`로 읽습니다.
- `requests`는 HTTP 요청, `feedparser`는 뉴스 RSS·Atom 파싱, `discord.py` 2.7.1은 Discord 연결과 전송, `loguru`는 로그를 담당합니다.
- `python-dotenv`는 `.env`를 읽습니다. `Protego`는 운영체제와 Python 패치 버전에 관계없이 `robots.txt`의 와일드카드와 요청 간격을 해석합니다. [Protego](https://pypi.org/project/Protego/0.7.0/)

## Discord 설정

1. Discord Developer Portal에서 애플리케이션과 Bot을 만들고 토큰을 발급합니다. [Discord Developer Portal](https://discord.com/developers/applications)
2. 서버에 `bot` 범위로 설치합니다. 알림 채널에 **View Channel**, **Send Messages**, **Embed Links** 권한을 부여합니다. 관리자 알림 채널에는 보기와 메시지 전송 권한이 필요합니다. 수집·발송 작업은 별도의 특권 인텐트 없이 동작합니다. [Discord 앱 설치 안내](https://docs.discord.com/developers/quick-start/getting-started)
3. Discord에서 개발자 모드를 켜고, 각 텍스트 채널에서 **채널 ID 복사**를 선택합니다. [채널 ID 복사 안내](https://support.discord.com/hc/en-us/articles/206346498-Where-can-I-find-my-User-Server-Message-ID)
4. `.env`에 `DISCORD_BOT_TOKEN`과 활성 수집 대상의 채널 ID를 입력합니다. 관리자 채널은 `DISCORD_ADMIN_CHANNEL_ID`에 지정할 수 있습니다. 각 수집 대상 및 관리자 채널에는 서로 다른 ID를 사용합니다.

`GITHUB_TOKEN`은 선택 사항입니다. 비인증 REST API 한도는 IP당 시간당 60회입니다. 공유 IP를 사용하거나 장기 중단 후 많은 증분을 처리할 때는 공개 CVE 저장소를 조회할 수 있는 읽기 권한만 부여한 토큰을 설정할 수 있습니다. [GitHub REST API 요청 한도](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)

## Windows에서 실행

처음 설정할 때 프로젝트 폴더에서 다음 명령을 실행합니다. VS Code에서는 `.venv\Scripts\python.exe`를 Python 인터프리터로 선택할 수 있습니다.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

`.env`에 토큰과 채널 ID를 입력한 다음 실행합니다. 누락된 필수 값은 환경 변수 이름으로 표시됩니다.

```powershell
.\.venv\Scripts\python.exe main.py
```

## Rocky Linux에 Docker로 배포

서버에 Docker Engine과 Compose 플러그인을 설치하고 프로젝트를 복사합니다. [Rocky Linux용 Docker Engine 설치](https://docs.docker.com/engine/install/rockylinux/)

```bash
cp .env.example .env
chmod 600 .env
${EDITOR:-vi} .env
docker compose up -d --build
docker compose logs -f secnews
```

컨테이너는 일반 사용자로 실행되며, 공개 포트 없이 외부 HTTPS와 Discord Gateway에 연결합니다. Compose의 `data`와 `logs` 이름 있는 볼륨에 DB와 로그를 저장하고, 비정상 종료 후 자동 재시작합니다. 일반 재시작·재배포에서는 같은 프로젝트 이름과 볼륨을 사용합니다. `docker compose down -v`는 이 볼륨을 삭제합니다.

## 설정과 운영

- `config.toml`에서 수집 주기, HTTP 타임아웃, 재시도, 로그 수준과 보관 기간을 조정합니다. 다른 파일을 사용하려면 `SECNEWS_CONFIG`에 경로를 지정합니다. 상대 DB·로그 경로는 설정 파일의 위치를 기준으로 처리합니다.
- 새 뉴스 출처는 `[[news.feeds]]`에 고유 `id`, `name`, 확인된 공식 `url`, 채널 ID를 담을 환경 변수 이름 `channel_env`를 추가합니다. 해당 환경 변수에 채널 ID를 입력합니다. 피드별 주기는 `interval_minutes`, 요약 길이는 `summary_chars`로 설정합니다. `enabled = false`로 수집을 멈출 수 있습니다. 출처의 ID를 바꾸면 새 출처로 초기화됩니다.
- 데일리시큐와 보안뉴스는 RSS의 발행 시각에 시간대를 생략합니다. `publication_utc_offset_minutes = 540`은 이 ISO 시각을 한국 시간으로 해석해 UTC로 저장하는 설정입니다. 피드에 다시 나타난 기사의 저장된 발행 시각도 갱신합니다.
- Linux 이미지에는 빌드 시점의 설정 파일이 들어갑니다. 설정이나 코드를 수정한 뒤 `docker compose up -d --build`를 실행합니다. 컨테이너 안에서 기본 DB·로그 경로를 변경하는 경우 대응하는 볼륨 마운트도 확인합니다.
- 기본 DB는 `data/secnews.db`입니다. 파일 로그는 실행 환경의 날짜 기준으로 매일 회전하고 7일간 보관합니다. 레코드와 전송 이력에는 자동 삭제를 적용하지 않습니다.
- CTFtime 최초 수집에서 생략됐던 대회는 최신 피드에서 다시 확인되고 알림 대상이면 한 번 전송합니다.
- CVE 갱신과 반려된 CVE는 DB에 반영합니다. 이미 알려진 CVE 갱신, 반려된 CVE, 종료된 CTF의 새 알림은 생략합니다. 채널 ID를 변경하면 이후 신규 대기열부터 새 채널을 사용하고, 기존 대기 작업은 생성 당시 채널로 전송합니다.
- HTTP는 연결·읽기 타임아웃을 지정하고 일시적 장애에 기본 3회 재시도합니다. 피드에 제공되는 ETag와 Last-Modified를 저장하고, 게시자의 `robots.txt` 및 `Retry-After`를 반영합니다.
- Discord 전송 실패는 DB에 기록하고 기본 4회 재시도합니다. 관리자 채널을 지정하면 최종 실패를 모아 기본 한 시간 간격으로 알립니다. 관리자 전송 자체가 실패하면 로그에 남깁니다.

피드 보존 범위보다 긴 장애가 발생하면 뉴스나 CTF를 놓칠 수 있습니다. CVE는 저장한 Git 이력을 재생하지만 장기 장애 후에는 API 한도와 변경량에 따라 복구에 시간이 걸립니다. Discord 수신 후 SQLite에 성공 여부를 기록하기 전에 프로세스가 종료되면, Discord의 nonce 검증 기간을 지나 재시도되는 메시지가 중복될 수 있습니다. 세부 내용과 검증 결과는 [ARCHITECTURE.md](ARCHITECTURE.md)와 [TESTING.md](TESTING.md)에서 확인할 수 있습니다.
