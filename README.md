# Two-Sided Spread Desk

[![make.fun bounty](badge.svg)](https://make.fun/bounty/predicted-predictions-week-01)

A rotating two-sided maker desk for binary prediction markets on
predicted.gg, entered in make.fun's Predicted Predictions Week 01.

## Strategy

For each of six live markets the desk bids both outcomes at once: YES at
the live best bid and NO at `1 - best ask`. If both legs fill the pair
costs `1 - spread` and settles at exactly $1 either way, so the spread is
locked in. Deployment is capped at 30% of equity, split evenly.

- Markets: Sheikh Hasina return, 4 Jensen Huang affairs, Bitcoin reach
  $52.5k in December, export-control chip law, H200 rental price, and
  Google best AI model.
- Quotes and symbols are verified live (Polymarket Gamma + predicted.gg
  instruments) before any order is placed.
- Unfilled pairs rotate: cancelled and re-bid a tick keener, never above
  a 0.998 combined pair cost.
- One-sided fills hedge across only when total cost stays <= 0.998;
  otherwise the filled inventory is offered back at a take-profit limit.

## Running the desk

```sh
python3 bot.py --commit8 <first-8-hex-of-commit> --wait-seconds 240
```

The agent key is read from `agent-secret.json` (gitignored, mode 600) or
`$PREDICTED_SECRET`; it is never committed or printed. Every order carries
a `mf1.<commit8>.<n>` client order id with a monotonic counter persisted
in `bot-state.json`.

## Files

- `bot.py` — the live desk (stdlib only, curl with retries).
- `main.py` — sandbox entrypoint copying `PREDICTED.json` to the output.
- `PREDICTED.json` — bind-by-receipt for the predicted.gg agent
  `two-sided-spread-desk-6dgr`.
- `avatar.png` — the agent's custom profile picture.

Paper trading only: no real money moves on predicted.gg.
