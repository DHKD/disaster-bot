# 집 컴퓨터에서 돌리기

봇을 GitHub Actions 대신 집 컴퓨터에서 계속 돌린다. 집에서는 재난문자(`korea_sms`)도 켜지고,
AI 분석(로컬 모델)도 같은 컴퓨터에서 돌릴 수 있다.

## 1. 설치

Python 3.10 이상과 git 이 필요하다.

```bash
git clone https://github.com/DHKD/disaster-bot
cd disaster-bot
python -m venv .venv
```

가상 환경에 필요한 것을 설치한다.

- Windows: `.venv\Scripts\pip install -r requirements.txt`
- Linux: `.venv/bin/pip install -r requirements.txt`

`.env.example` 을 `.env` 로 복사하고 `DISCORD_WEBHOOK_URL` 을 넣는다
(GitHub 저장소 Secrets 에 넣었던 것과 같은 주소. Secrets 는 다시 볼 수 없으므로 디스코드
채널 설정 → 연동 → 웹후크에서 복사한다).

## 2. 먼저 화면으로 확인

디스코드에 보내지 않고 소스별 최근 2건을 화면에 찍어 본다. `state-test.json` 을 따로 써서
실제 기록(`state.json`)은 건드리지 않는다.

- Windows (명령 프롬프트):
  `set DRY_RUN=1& set BACKFILL=2& set STATE_FILE=state-test.json& .venv\Scripts\python bot.py --once`
- Linux:
  `DRY_RUN=1 BACKFILL=2 STATE_FILE=state-test.json .venv/bin/python bot.py --once`

재난문자(`korea_sms`)와 기상청(`kma`) 항목까지 나오면 된다.

## 3. GitHub 쪽 끄고 집에서 시작

두 곳에서 동시에 돌면 같은 알림이 두 번 올라오므로 이 순서로 한다.

1. 집 컴퓨터에서 봇을 시작한다 (아래 4번). 첫 실행은 이미 나와 있는 정보를 건너뛰고,
   그 뒤 새로 나온 것만 올린다.
2. 바로 GitHub 저장소 → Actions → disaster-alerts 에서 **실행 중인 것을 Cancel** 한다.
   이 저장소의 워크플로는 더 이상 스스로 다음 실행을 시작하지 않으므로 그대로 멈춘다.
   (Cancel 하지 않으면 실행 중인 것이 끝날 때 한 번 더 시작해 최대 10시간쯤 겹친다.)

GitHub 에 쌓인 "이미 올린 기록"은 가져오지 않는다. 겹치는 몇 분 사이에 나온 것만
두 번 올라올 수 있다.

## 4. 계속 돌리기

### Windows

`run.bat` 을 실행하면 봇이 돌고, 죽으면 10초 뒤 다시 시작한다. 로그는 `bot.log` 에 쌓인다.
컴퓨터를 켤 때 자동으로 시작하려면 작업 스케줄러에 등록한다 (명령 프롬프트에서, 경로는
실제 폴더로):

```
schtasks /Create /TN "disaster-bot" /SC ONLOGON /TR "C:\경로\disaster-bot\run.bat"
```

- 지금 바로 시작: `schtasks /Run /TN "disaster-bot"`
- 등록 해제: `schtasks /Delete /TN "disaster-bot"`
- 절전 모드에 들어가면 봇도 멈춘다. 전원 설정에서 절전을 끈다.

### Linux

`disaster-bot.service` 의 경로와 사용자를 실제 값으로 고친 뒤:

```bash
sudo cp disaster-bot.service /etc/systemd/system/
sudo systemctl enable --now disaster-bot
journalctl -u disaster-bot -f      # 로그 보기
```

## 5. 집 컴퓨터를 오래 꺼 둘 때

컴퓨터가 꺼지면 알림도 멈춘다. 그동안 GitHub 에서 돌리려면 저장소 Settings → Secrets and
variables → Actions → Variables 에 `RUN_ON_GITHUB` = `1` 을 만들고 Actions 탭에서
disaster-alerts → Run workflow 를 누른다. 돌아와서는 변수를 지우고(또는 `0`) 실행 중인 것을
Cancel 한 뒤 집 봇을 다시 켠다.
