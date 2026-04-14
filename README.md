# APRS / Meshtastic / CoT Gateway - starter skeleton

To jest szkielet projektu pod offline gateway między APRS, Meshtastic i CoT/ATAK.

## Co już jest

- modularna struktura katalogów
- centralny model danych `PositionEvent`
- deduplikacja zdarzeń
- prosty router zdarzeń
- generator APRS pozycji
- minimalny parser APRS (startowy)
- stub Meshtastic
- stub CoT z generowaniem XML
- adapter AGWPE w trybie startowym/dev

## Co jeszcze NIE jest gotowe

- pełny parser APRS
- pełna implementacja AGWPE binary frames
- pełny KISS
- MQTT/serial Meshtastic
- prawdziwa wysyłka CoT UDP
- trwały rate limiter i cache loop protection per backend

## Uruchomienie

```bash
cd project
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

## Tryby pracy

### 1. Demo bez Direwolf

Jeżeli nie działa AGWPE na `127.0.0.1:8000`, aplikacja uruchomi się w trybie testowym i wstrzyknie własny event.

### 2. Dev z pseudo-AGWPE tekstowym

Aktualny adapter czyta linie tekstowe zakończone `\n`. To jest tryb pomocniczy do budowy parsera, a nie docelowa implementacja binarna AGWPE.

## Następny sensowny krok

1. dodać pełny parser APRS pozycji i wiadomości
2. zaimplementować binary AGWPE frames
3. dodać KISS framing
4. dodać UDP sender dla CoT
5. dodać MQTT/serial Meshtastic
