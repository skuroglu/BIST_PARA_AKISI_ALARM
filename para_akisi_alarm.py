name: BIST Para Akisi Alarm

on:
  schedule:
    # UTC 07:00-14:45 her 15 dk = Turkiye 10:00-17:45
    - cron: '*/15 7-14 * * 1-5'
  workflow_dispatch:

permissions:
  contents: write

concurrency:
  group: bist-para-akisi-alarm
  cancel-in-progress: false

jobs:
  para-akisi-alarm:
    runs-on: ubuntu-latest
    timeout-minutes: 10

    steps:
      - name: Depoyu indir
        uses: actions/checkout@v4
        with:
          persist-credentials: true

      - name: Python kur
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Gerekli paketi kur
        run: pip install requests

      - name: Para akis alarm kontrolu
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
          AI_DESK_DISPATCH_TOKEN: ${{ secrets.AI_DESK_DISPATCH_TOKEN }}
          PORTFOY_READ_TOKEN: ${{ secrets.PORTFOY_READ_TOKEN }}
        run: python para_akisi_alarm.py

      - name: Alarm durumunu GitHub'a kaydet
        if: always()
        shell: bash
        run: |
          if [ -f alarm_state.json ]; then
            git config user.name "github-actions[bot]"
            git config user.email "github-actions[bot]@users.noreply.github.com"
            git add alarm_state.json
            if git diff --cached --quiet; then
              echo "Alarm durumunda yeni degisiklik yok."
            else
              git commit -m "Para akisi alarm durumu guncellendi"
              git push origin HEAD:main
            fi
          else
            echo "alarm_state.json olusmadi; kaydedilecek durum yok."
          fi
