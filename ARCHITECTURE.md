# SecNews Bot 아키텍처

## 구성과 데이터 흐름

```mermaid
flowchart LR
    RSS[보안 뉴스 RSS·Atom] --> News[뉴스 수집기]
    GitHub[CVE List V5 증분 커밋] --> CVE[CVE 수집기]
    Upcoming[CTFtime 예정 대회 RSS] --> CTF[CTF 수집기]
    News --> DB[(SQLite)]
    CVE --> DB
    CTF --> DB
    DB --> Sender[Discord 전송 작업]
    Sender --> Channels[출처별 Discord 채널]
    Sender --> Admin[선택 관리자 채널]
```

`main.py`가 설정과 스키마를 준비한 후 Discord 연결을 시작합니다. 첫 `READY` 이벤트에서 출처별 수집 작업과 전송 작업을 한 번씩 생성합니다. 각 수집 작업은 현재 주기가 끝난 뒤 다음 주기를 실행합니다. 재연결 동안에도 수집을 진행하고 연결이 복구되면 대기 중인 알림을 전송합니다. 종료 신호에서는 새 작업을 멈추고 진행하던 저장·전송 및 세션 종료를 기다립니다.

HTTP와 DB 작업은 `asyncio.to_thread`에서 실행합니다. 수집기마다 요청 세션과 재시도를 두므로, 예를 들어 특정 뉴스에 요청 제한이 걸려도 다른 수집기는 주기를 이어갈 수 있습니다. Discord 전송 작업은 새 대기 기록이 생성되면 즉시 깨어납니다. 실패 재시도 및 재연결 후 작업 유실에 대비해 최대 5초 간격으로 대기열도 다시 확인합니다.

| 위치 | 역할 |
| --- | --- |
| `main.py`, `config.py`, `config.toml` | 실행과 종료, 설정 검증, 출처 및 주기 정의 |
| `collectors/news.py`, `collectors/feeds.py` | RSS·Atom 기사와 공유 피드 조건부 요청, `robots.txt` 처리 |
| `collectors/cve.py` | CVE 증분 위치 추적, 변경된 레코드와 CVSS 정보 읽기 |
| `collectors/ctf.py`, `collectors/models.py` | CTFtime RSS 확장 필드와 수집 레코드 정의 |
| `database/db.py`, `database/schema.sql` | 트랜잭션, 출처 초기화·증분 위치, 중복 판별과 전송 상태 |
| `bot/client.py`, `bot/sender.py`, `bot/embeds.py` | 작업 예약, Discord 전송, 관리자 알림과 메시지 표현 |
| `utils/http.py`, `utils/validators.py`, `utils/logger.py` | 재시도, URL·UTC 검증, 토큰 마스킹과 로그 회전 |

## SQLite 구조

| 테이블 | 고유 키와 관계 | 저장 정책 |
| --- | --- | --- |
| `sources` | `id` | 최초 성공 여부, 시도·성공 시각, 연속 실패 횟수, 커밋 SHA 또는 피드 URL과 조건부 요청 검증자 |
| `news` | `link`, `source → sources.id` | 기사 URL을 원래 쿼리 문자열과 함께 저장. FeedBurner가 원문 URL을 제공하면 그 주소 사용 |
| `cves` | `cve_id` | 신규·갱신 데이터를 저장. 갱신 시 첫 수집 시각 보존 |
| `ctfs` | `event_id` | 대회 ID 기준으로 등록하고 일정이 바뀌면 해당 행 갱신 |
| `deliveries` | `(data_type, data_id, channel_id)` | 시도 번호, 다음 시도 시각, 전송 결과·메시지 ID 및 관리자 알림 시도 시각 |

싱글 인스턴스 배포를 기준으로 설계했습니다. SQLite의 `UNIQUE` 인덱스와 파라미터 바인딩으로 중복을 판별합니다. `deliveries`의 생성 컬럼에 외래 키를 두어 세 유형의 원본 레코드를 검증합니다. Discord snowflake는 SQLite의 부호 있는 정수 범위와 독립적으로 보존하기 위해 문자열로 저장합니다. DB 시각은 고정 길이 ISO 8601 UTC 문자열로, Embed 시각은 Discord 클라이언트가 지역 시간으로 표시하는 타임스탬프로 전달합니다.

각 DB 작업은 연결을 열고 종료 시 명시적으로 닫습니다. WAL은 읽기와 쓰기의 경합을 줄이고, 5초 `busy_timeout`은 일시적으로 쓰기 잠금이 걸렸을 때 기다릴 수 있게 합니다. 쓰기 트랜잭션은 `BEGIN IMMEDIATE`를 사용합니다. 잠금이나 I/O 오류는 로그에 남기고 연결의 트랜잭션을 롤백합니다. 운영 DB는 컨테이너 로컬 디스크의 이름 있는 볼륨을 사용합니다.

## 초기화와 체크포인트

1. 출처의 `last_attempt_at`을 기록한 후 외부 데이터를 읽고 검증합니다.
2. 새 레코드는 고유 키로 삽입합니다. 뉴스와 CVE의 첫 성공 수집은 `skipped`로 저장하고, 이후 주기부터 전송 대상에 `pending`을 생성합니다. CTFtime은 첫 수집부터 알림 대상 대회를 `pending`으로 저장합니다.
3. 데이터, 전송 상태, 초기화 완료 여부, `last_success_at`, 체크포인트를 같은 트랜잭션으로 커밋합니다. 수집이나 저장 실패는 기존 체크포인트를 유지하고 연속 실패 횟수에 반영합니다.

이전 버전에서 첫 수집을 이유로 생략한 CTF는 현재 피드에서 다시 수집하고 알림 대상임을 확인하면 같은 전송 기록을 `pending`으로 바꿉니다.

CVE 페이지 조회는 그 주기의 최신 SHA에 고정합니다. 저장한 SHA까지 이력을 따라간 뒤 가장 오래된 증분부터 기본 32개를 처리합니다. 동일 묶음에서 여러 번 바뀐 레코드는 그 묶음의 마지막 SHA에 있는 JSON을 한 번만 가져옵니다. 처음 본 ID도 공식 증분이 `updated`로만 보고하면 갱신 항목으로 저장하고 알림을 생략합니다. CVSS는 CNA가 제공한 값을 우선하고 값이 없으면 ADP를 확인합니다. 정보가 빠져 있을 때에는 데이터 값과 DB의 NULL을 그대로 사용합니다. [CVE List V5 레코드 컨테이너](https://github.com/CVEProject/cvelistV5#cve-record-containers)

## 전송 상태와 장애 복구

| 상태 | 의미 |
| --- | --- |
| `pending` | 최초 대기 중이거나 전송 작업에 예약됨 |
| `sent` | Discord가 반환한 메시지 ID와 완료 시각 저장 |
| `failed` | 전송 실패. `next_attempt_at`이 있으면 시각에 맞춰 다시 시도 |
| `skipped` | 출처 최초 수집, 기존 CVE 갱신, 반려 또는 대회 종료·미정 등의 사유로 생략 |

전송 작업은 DB에서 한 건을 예약한 뒤 트랜잭션을 닫고 Discord를 호출합니다. 예약 지속 시간은 전송 제한 시간에 15초를 더한 값입니다. 프로세스가 중단되면 기간이 지난 예약을 다음 전송 작업이 가져갑니다. 결과 기록에는 시도 번호를 확인해 뒤늦은 결과가 다음 시도를 덮는 일을 막습니다. 전송 직전에 반려 CVE와 CTF 종료 시각을 다시 확인합니다.

전송 대기열의 고유 키는 같은 알림이 여러 번 예약되는 것을 막습니다. 전송 시 같은 출처 식별자와 채널에서 결정적으로 계산한 nonce를 전달합니다. `discord.py` 2.7.1은 이 경우 Discord의 `enforce_nonce`를 활성화합니다. Discord는 최근 몇 분 안의 nonce를 확인하므로, 성공 응답이 DB에 기록되기 전 장시간 중단된 작업은 재시도 시 중복될 수 있습니다. [Discord Create Message](https://docs.discord.com/developers/resources/message#create-message) · [discord.py 2.7.1 구현](https://github.com/Rapptz/discord.py/blob/v2.7.1/discord/http.py)

HTTP는 연결·읽기 오류와 일시적 HTTP 오류를 지수 백오프로 재시도합니다. GitHub 제한 응답과 `Retry-After`를 고려하며 대기 시간이 길면 해당 수집기만 다음 시도를 미룹니다. Discord는 `discord.py`의 요청 제한 처리를 사용하고 전송이 끝까지 실패하면 별도의 대기 시각을 DB에 기록합니다. 관리자 알림 시도 시각도 DB에 저장해 재시작 후 같은 실패 내역을 반복 통지하지 않습니다.

## 개발 단계

| 단계 | 구현과 결정 |
| --- | --- |
| 1. 환경 분석 | Windows Python 3.14 가상환경을 확인하고 빈 `main.py`를 진입점으로 사용. 빈 `requirement.txt`를 `requirements.txt`로 교체 |
| 2. 구조·DB 설계 | 수집기, DB, Discord 작업을 모듈화하고 출처·전송 상태를 같은 DB에 배치 |
| 3. DB·로그 | SQLite WAL, 고유 제약 조건, 날짜별 Loguru 파일과 토큰 마스킹 적용 |
| 4. 뉴스와 Discord | 다섯 공식 RSS 조회, Atom 호환, 채널별 Embed 전송, 멘션 차단 구현 |
| 5. CVE·CTF | CVE 커밋 단위 재생과 CTFtime 공식 RSS로 필요한 레코드만 수집 |
| 6. 상태와 장애 대응 | 출처별 최초 성공, 원자적 저장, 전송 예약과 재시도, 요청 제한 반영 |
| 7. 테스트 | Mock, 임시 DB, 운영 데이터 읽기 검사와 인덱스 측정 |
| 8. 배포 | Python slim 기반 이미지, 일반 사용자, DB·로그 볼륨과 종료 유예 시간 구성 |
| 9. 문서와 검토 | Windows·Rocky Linux 실행 절차, 검증 결과와 운영 한계 기록 |
