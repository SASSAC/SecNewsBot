# SecNews Bot 테스트 및 검증

2026-12-07 한국 시간 기준으로 Windows와 Docker Desktop의 Linux 컨테이너에서 검증했습니다. 단위·통합 테스트에서는 HTTP와 Discord를 Mock으로 대체하고 테스트마다 임시 SQLite 파일을 사용했습니다. 공개 출처 읽기 검사는 실제 HTTP 응답을 파싱해 결과 수만 확인했습니다.

## 테스트 실행

가상환경에서 `requirements.txt`를 설치하고 다음 명령을 실행합니다.

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -v
.\.venv\Scripts\python.exe -X utf8 -m tests.benchmark_database
```

Linux Python 환경에서는 `python -m unittest discover -v`와 `python -m tests.benchmark_database`로 실행할 수 있습니다. Docker 이미지 설정만 검증할 때는 `docker compose config --no-env-resolution --quiet`를 사용합니다.

## 실행 결과

| 검증 | 결과 |
| --- | --- |
| Windows Python 3.14.3, SQLite 3.50.4 | 단위·통합 테스트 38개 통과, 1.399초. `pip check` 통과 |
| Docker Linux Python 3.14.10, SQLite 3.40.1 | 네트워크가 차단된 컨테이너에서 같은 테스트 38개 통과, 1.259초 |
| Python 형식 및 정적 검사 | Ruff 0.17.6의 79자 형식과 `E`, `F`, `I` 검사 통과 |
| Docker 이미지 및 Compose | Compose 설정 검사와 이미지 빌드 성공. 실행 사용자 UID 10001, `unless-stopped` 정책 확인 |
| Docker 데이터 지속성 | 컨테이너 재시작 및 강제 재생성 후 테스트 기사, 출처 초기화 상태, 체크포인트, `skipped` 전송 기록 및 Loguru 파일을 다시 읽어 확인 |
| 토큰 마스킹 | 테스트 로그에 넣은 문자열이 파일에서 `[REDACTED]`로 저장되는지 컨테이너에서 확인 |

Docker 지속성 검증은 실제 Compose 서비스의 이름 있는 볼륨을 사용하는 별도 프로젝트에서 수행했습니다. 봇의 SQLite 초기화, 수집 저장 트랜잭션, 로그 설정 모듈을 호출해 테스트 데이터를 썼습니다. 검증 후 테스트 프로젝트의 컨테이너, 네트워크와 볼륨을 정리했습니다.

### 테스트 범위

| 항목 | 검증한 동작 |
| --- | --- |
| RSS·Atom | 제목, URL, UTC 발행 시각, HTML 요약 평문화, 상대 URL, 55개 항목, 빈 피드 처리 |
| 피드 HTTP | 조건부 요청과 304, 리디렉션 대상 robots 와일드카드 차단, 비정상 응답 파싱 오류 |
| CVE | CNA·ADP 정보와 CVSS, 누락 필드 허용, 증분의 신규·갱신 구분, 페이지 재생, 체크포인트와 GitHub 토큰 적용 범위 |
| CTF | 회차 ID, 시각과 링크, 필드 누락, 종료·미정 대회 제외, 저장 후 일정 갱신 |
| 최초 수집 및 재시작 | 최초 `skipped`, 신규 출처만 초기화, 실패 시 미초기화, 트랜잭션 롤백, DB 재연결 후 상태 유지 |
| 중복 및 동시성 | URL·CVE ID·CTF ID 고유 인덱스, 외래 키, 이전 수집 시도의 덮어쓰기 방지, 전송 예약 동시 경쟁과 만료 |
| 전송 정상 경로 | 세 유형의 채널별 전송, 메시지 ID 저장, Embed 길이 제한, 멘션 차단 |
| 전송 장애 | 시간 초과와 실패 재시도, 동일 nonce 사용, 최종 실패와 관리자 알림 간격, 알림 실패 기록 |
| HTTP 장애 | 연결 시간 초과 후 세 번 재시도, 지수 백오프, 429 및 GitHub 403·429에서 서버 대기 시각 반영 |
| 작업 격리와 종료 | 한 출처의 실패 중 다른 출처가 저장·전송, Discord 재연결 시 작업 재사용, 종료 신호에서 작업과 클라이언트 정리 |
| 환경 변수 | 누락된 토큰과 채널 ID의 이름이 시작 오류에 표시됨 |

## 공개 출처 실제 응답

기본 설정과 동일한 수집 코드로 읽어 파싱된 레코드 수입니다. 피드 항목 수와 CVE 증분 크기는 조회 시점에 따라 달라집니다.

| 출처 | 유효 레코드 수 |
| --- | ---: |
| SecurityWeek | 10 |
| BleepingComputer | 15 |
| The Hacker News | 50 |
| 데일리시큐 | 50 |
| 보안뉴스 | 50 |
| CVE List V5 | 최신 증분 6건 · `new` 4건 |
| CTFtime | 25건 · 모두 시작·종료 시각 포함 |

직전 CVE 체크포인트 `940e7f80`을 전달해 후속 수집을 실행했습니다. 새 커밋 `6df09309`까지 증분을 재생하며 13건을 파싱했고, 이 중 11건이 공식 증분의 `new` 항목이었습니다.

보안뉴스 공식 전체기사 주소와 게시자 CDN 주소 모두 HTTP 200을 확인했습니다. 설정에는 게시자의 RSS 안내에 있는 `www.boannews.com` 주소를 사용했습니다. 웹 도구가 XML을 표시하지 못한 주소와 Windows 샌드박스에서 연결이 거절된 주소는 승인된 읽기 전용 HTTPS 요청으로 확인했습니다. [보안뉴스 RSS 안내](https://www.boannews.com/rssIndex.html)

## 대용량 중복 판별

Windows 임시 SQLite에 테스트 기사만 채웠습니다. 각 단계에서 이미 있는 URL을 고정된 난수 순서로 10,000개 선택해 `INSERT ... ON CONFLICT(link) DO NOTHING`을 실행했습니다. 모든 단계에서 중복 삽입 건수는 0이었습니다.

| 기사 수 | 앞 단계 이후 데이터 추가 | 중복 10,000회 처리 | 시도당 평균 |
| ---: | ---: | ---: | ---: |
| 10,000 | 0.035초 | 0.009초 | 0.94µs |
| 100,000 | 0.452초 | 0.048초 | 4.76µs |
| 1,000,000 | 8.774초 | 0.224초 | 22.43µs |

세 규모 모두 `EXPLAIN QUERY PLAN` 결과에 `SEARCH news USING COVERING INDEX sqlite_autoindex_news_1 (link=?)`가 표시됐습니다. 단위 테스트에서 `cves.cve_id`와 `ctfs.event_id` 조회에도 고유 인덱스가 사용되는 것을 확인했습니다. 위 시간은 한 연결에서 중복 삽입 구문을 반복한 시험값이며 수집부터 전송까지 걸리는 시간은 포함하지 않습니다.

## 검증 중 수정한 문제

- Windows 샌드박스에서 임시 디렉터리 쓰기가 거부돼 SQLite 테스트가 처음에는 실패했습니다. 임시 DB 접근이 가능한 로컬 실행으로 전환해 전체 테스트와 벤치마크를 완료했습니다.
- `Content-Type` 헤더가 생략된 빈 피드를 잘못된 XML로 처리하던 부분을 수정하고 회귀 테스트로 확인했습니다.
- Windows Python 3.14.3의 기본 `robotparser`가 와일드카드 금지 경로를 처리하지 못하는 것을 확인했습니다. Protego를 적용해 다른 호스트로 리디렉션되는 피드의 금지 규칙도 검증했습니다.
- 처음 확인할 때 Docker Desktop이 중지된 상태였습니다. 엔진을 시작한 뒤 컨테이너 빌드, 실행과 볼륨 재시작 검증을 완료했습니다.

## 검증 범위 밖과 알려진 한계

- 실제 Discord Bot Token 및 채널 ID를 사용한 로그인, 서버 권한, 메시지 수신은 미검증입니다. 채널 라우팅, 오류와 재시도는 Mock으로 검증했습니다.
- 실제 Rocky Linux 호스트와 장기 연속 운영은 미검증입니다. Linux 이미지 실행과 볼륨 유지 여부는 Docker Desktop의 Linux 엔진에서 확인했습니다.
- 뉴스·CTFtime 피드는 게시자가 보존하는 항목까지만 복구할 수 있습니다. 특정 기사 주소의 쿼리나 경로가 바뀌면 별도 URL로 저장됩니다. 큰 HTTP 응답은 수집 작업의 메모리 사용을 제한하기 위해 8 MiB를 넘으면 실패로 기록합니다.
- 최초 CVE 수집 기준은 최신 공식 증분입니다. 이후 저장된 SHA부터 변경을 재생합니다. 중단 기간이 길어 GitHub 요청 한도를 넘으면 처리가 지연되며, 원본 이력이 재작성돼 SHA가 사라지면 오류를 기록하고 체크포인트를 유지합니다.
- Discord가 메시지를 받은 뒤 SQLite에 성공 기록을 남기기 전에 장시간 중단되면 재시도 과정에서 중복 알림이 발생할 수 있습니다. [`enforce_nonce` 동작](https://docs.discord.com/developers/resources/message#create-message)
