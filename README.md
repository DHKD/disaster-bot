# 재난 알림 디스코드 봇

전세계 규모 4 이상 지진, 쓰나미 전문, 화산 활동, 그리고 국내 지진·재난문자를
디스코드 채널에 자동으로 올려 주는 봇입니다.

| 소스 | 내용 | 주기 |
|---|---|---|
| `usgs` | USGS 전세계 지진 (기본 M4.0+). 규모 0.3 이상 수정, PAGER 등급 변경, 쓰나미 플래그 추가 시 `[갱신]` 재게시 | 30초 |
| `jma` | 일본 기상청 지진(진도 4 이상 또는 규모 5.5 이상)·쓰나미 예보·특별 정보 | 30초 |
| `tsunami` | NOAA PTWC(태평양) · NTWC(북미) 쓰나미 전문 — 원문 텍스트 포함 | 60초 |
| `volcano_usgs` | USGS 화산 통보 (VAN/VONA, 정보 성명, 상황 보고) | 5분 |
| `volcano` | 스미스소니언 GVP / USGS 주간 전세계 화산활동 보고 | 10분 |
| `gdacs` | GDACS 전세계 재난 (쓰나미·화산·태풍·홍수·산불, 기본 주황 등급 이상) | 5분 |
| `space` | NOAA 우주기상 경보 — 지자기 폭풍(G)·태양 복사 폭풍(S)·전파 두절(R), 기본 3등급 이상 | 5분 |
| `kma` | 기상청 국내 지진 (규모 2.0 이상 전부) | 60초 |
| `korea_sms` | 행정안전부 재난문자 (국민안전24) — 전국, 모든 재난 유형 | 60초 |
| `summary` | 일일 요약 — 지난 24시간의 전세계·국내 지진 정리 | 하루 한 번 (오전 9시) |

한반도 주변(서울에서 1,000km 이내) 지진은 규모 3.0부터 올리고 `📍 [한반도 주변]`으로 표시하며,
규모 5.5 이상이면 멘션을 붙입니다. 소스가 30분 넘게 응답하지 않으면 `⚙️ 봇 상태` 글로 알립니다.

영어 전문(쓰나미·화산·GDACS)은 원문 바로 뒤에 한국어 자동 번역(Google)을 이어서 올리고,
해외 지진은 제목의 지명을 한국어로 함께 표기합니다 (`TRANSLATE=0`으로 끌 수 있음).

API 키는 필요 없습니다. 디스코드 웹훅 URL(또는 봇 토큰)만 있으면 됩니다.

## 실행

```bash
pip install -r requirements.txt
cp .env.example .env      # DISCORD_WEBHOOK_URL 입력
python3 bot.py
```

- 디스코드에 보내지 않고 화면으로만 확인: `DRY_RUN=1 BACKFILL=2 python3 bot.py --once`
- 첫 실행 때는 과거 정보를 쏟아내지 않도록 기존 항목을 건너뛰고, 그 뒤 새로 나온 것만 올립니다
  (`BACKFILL=N`으로 최근 N건 게시 가능). 이미 올린 항목은 `state.json`에 기록됩니다.
- 24시간 돌리는 방법(집 컴퓨터, Windows·Linux)은 [docs/home-setup.md](docs/home-setup.md)를 보세요.
- 재난문자·기상청은 국내 사이트라 **국내**에서 돌려야 안정적입니다.

설정 항목은 `.env.example`에 설명되어 있습니다 (채널 분리, 멘션, 지역 필터 등).

## GitHub Actions로 돌리기 (기본 꺼짐)

봇은 집 컴퓨터에서 돌리는 것이 기본이고, `.github/workflows/alerts.yml`은 스스로 시작하지 않습니다.
집 컴퓨터를 오래 꺼 둘 때만 저장소 변수 `RUN_ON_GITHUB=1`을 만들고 Actions 탭에서 **Run workflow**를
누르면, 약 5시간씩 감시하고 끝날 때마다 스스로 다음 실행을 시작합니다 (Secrets에 `DISCORD_WEBHOOK_URL`
필요, 재난문자는 GitHub 서버에서 접속이 막혀 꺼짐). 집 봇과 동시에 돌리면 알림이 두 번 올라옵니다.

## AI 사후 분석

큰 재난에 AI 분석 글을 이어 올리는 기능입니다. 기본값은 꺼져 있고, 집 컴퓨터의 로컬 모델(Ollama)로
돌립니다. 켜는 방법은 [docs/home-setup.md](docs/home-setup.md), 구상과 남은 작업은
[docs/ai-analysis.md](docs/ai-analysis.md)를 보세요.

## 테스트

```bash
python3 -m unittest discover tests
```
