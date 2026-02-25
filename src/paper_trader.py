"""
paper_trader.py — Full paper trading simulation engine.
Mirrors real Trader logic exactly but never places real orders.
All state persists to paper_state.json so it survives restarts.
"""

import json
import logging
import datetime
import os
from news_sentiment import NewsSentiment

DEFAULT_CONFIG = {
    # Strategy thresholds
    'stat_arb_threshold':        0.02,
    'volatility_threshold':      0.03,
    'high_prob_threshold':       0.85,
    'high_prob_max_entry':       0.92,
    # Position sizing
    'max_position_pct':          0.20,
    'kelly_scaling':             0.25,
    'kelly_min_edge':            0.02,
    'kelly_max_fraction':        0.20,
    # Exit rules
    'take_profit_pct':           0.15,
    'stop_loss_pct':             0.10,
    'trailing_stop_activation':  0.08,
    'trailing_stop_distance':    0.05,
    'max_hold_hours':            72,
    'max_days_to_expiry':        90,
    # Safety
    'max_positions':             3,
    'max_daily_trades':          10,
    'max_daily_loss_pct':        0.15,
    # News
    'news_enabled':              True,
    'news_veto_threshold':      -0.15,
    'news_boost_threshold':      0.05,
    'news_confidence_min':       0.30,
    # BTC cycle
    'btc_enabled':               True,
    'btc_entry_window_secs':     90,
    'btc_signal_threshold':      0.85,
    # Bankroll
    'starting_bankroll':         100.00,
}

PAPER_STATE_FILE = os.path.join(os.path.dirname(__file__), 'paper_state.json')


class PaperTrader:
    def __init__(self, api, notifier, config=None):
        self.api      = api
        self.notifier = notifier
        self.logger   = logging.getLogger(__name__)
        self.news     = NewsSentiment()
        self.config   = dict(DEFAULT_CONFIG)
        if config:
            self.config.update(config)

        self.bankroll    = self.config['starting_bankroll']
        self.watchlist   = []
        self.positions   = {}
        self.trade_log   = []
        self.trade_count = 0
        self._daily_start_bankroll    = self.bankroll
        self._daily_trades            = 0
        self._daily_reset_date        = datetime.date.today()
        self._daily_halted            = False
        self._trade_placed_this_cycle = False
        self._load_state()
        self.logger.info(f"[PAPER] Ready. Bankroll=${self.bankroll:.2f} | {len(self.trade_log)} trades in history")

    # ── Main loop ────────────────────────────────────────────────

    def run_trading_strategy(self):
        self._reset_daily_if_needed()
        self._trade_placed_this_cycle = False

        if self._daily_halted:
            self._check_exits(); return
        if self._is_daily_loss_exceeded():
            self._daily_halted = True
            self.logger.warning("[PAPER] Daily loss limit hit.")
            self._check_exits(); return
        if self._daily_trades >= self.config['max_daily_trades']:
            self._check_exits(); return

        markets        = self._fetch_all_markets()
        self.watchlist = []
        skip_exp = skip_px = 0

        for m in markets:
            try:
                if self._is_too_far_out(m):
                    skip_exp += 1; continue
                yb, nb = self._extract_prices(m)
                if yb is None or nb is None:
                    skip_px += 1; continue
                entry = self._analyze_market(m, yb, nb)
                if entry:
                    self.watchlist.append(entry)
                    if (entry['signal'] and not self._trade_placed_this_cycle and
                            len(self.positions) < self.config['max_positions']):
                        self._simulate_trade(entry)
            except Exception as e:
                self.logger.error(f"[PAPER] {m.get('ticker')}: {e}")

        self.watchlist.sort(key=lambda x: (not x['signal'], -x['closest_to_threshold']))
        sigs = sum(1 for w in self.watchlist if w['signal'])
        self.logger.info(
            f"[PAPER] {len(markets)} fetched | {len(self.watchlist)} analyzed | "
            f"{sigs} signals | trade={self._trade_placed_this_cycle} | "
            f"bankroll=${self.bankroll:.2f} | day P&L=${self.bankroll-self._daily_start_bankroll:+.2f}"
        )
        self._check_exits()
        self._save_state()

    # ── Simulated fill — no API call ─────────────────────────────

    def _simulate_trade(self, entry):
        ticker = entry['ticker']
        side   = entry['signal_side']
        price  = entry['signal_price_dollars']
        cents  = entry['signal_price_cents']
        strength = entry.get('signal_strength', 0.5)
        reason   = entry['signal_reason']

        if not price or not (1 <= cents <= 99): return
        key = f"{ticker}_{side}"
        if key in self.positions: return

        qty = self._kelly_size(strength, price)
        if qty <= 0:
            qty = int(self.bankroll * self.config['max_position_pct'] / price)
        if qty <= 0: return

        cost = price * qty
        self.bankroll -= cost
        self.trade_count += 1
        self._daily_trades += 1
        self._trade_placed_this_cycle = True

        self.positions[key] = {
            'ticker': ticker, 'side': side, 'quantity': qty,
            'entry_price': price, 'entry_cents': cents, 'cost': cost,
            'entered_at': datetime.datetime.now().isoformat(),
            'peak_price': price, 'trailing_active': False,
            'reason': reason, 'strength': strength,
        }
        self.logger.info(f"[PAPER] BUY {side.upper()} {ticker} {qty}x@{cents}c=${cost:.2f} | bankroll=${self.bankroll:.2f}")
        self.notifier.send_trade_notification(
            f"PAPER TRADE\nBUY {side.upper()} {ticker}\nQty:{qty}@{cents}c Cost:${cost:.2f}\n"
            f"Paper Bankroll: ${self.bankroll:.2f}\nReason: {reason}"
        )

    # ── Exit monitoring ──────────────────────────────────────────

    def _check_exits(self):
        if not self.positions: return
        to_close = []
        cfg = self.config
        for key, pos in list(self.positions.items()):
            ep  = pos['entry_price']
            pp  = pos.get('peak_price', ep)
            hrs = (datetime.datetime.now() - datetime.datetime.fromisoformat(pos['entered_at'])).total_seconds() / 3600
            if hrs >= cfg['max_hold_hours']:
                to_close.append((key, pos, ep, 'max_hold')); continue
            md = self.api.get_market_data(pos['ticker'])
            if not md or 'market' not in md: continue
            cp, _ = self._extract_prices(md['market'])
            if not cp or cp < 0.01: continue
            if cp > pp:
                pos['peak_price'] = cp; pp = cp
            gain = (cp - ep) / ep
            loss = (ep - cp) / ep
            if gain >= cfg['trailing_stop_activation']:
                pos['trailing_active'] = True
            if pos.get('trailing_active'):
                floor = pp * (1.0 - cfg['trailing_stop_distance'])
                if cp <= floor:
                    to_close.append((key, pos, cp, 'trailing_stop')); continue
            if gain >= cfg['take_profit_pct']:
                to_close.append((key, pos, cp, 'take_profit')); continue
            if loss >= cfg['stop_loss_pct']:
                to_close.append((key, pos, cp, 'stop_loss'))
        for key, pos, xp, reason in to_close:
            self._close_position(key, pos, xp, reason)

    def _close_position(self, key, pos, exit_p, reason):
        qty      = pos['quantity']
        ep       = pos['entry_price']
        proceeds = exit_p * qty
        cost     = pos['cost']
        pnl      = proceeds - cost
        self.bankroll += proceeds
        labels   = {'take_profit':'Take-Profit','trailing_stop':'Trailing Stop','stop_loss':'Stop-Loss','max_hold':'Max Hold'}
        self.trade_log.append({
            'ticker': pos['ticker'], 'side': pos['side'], 'quantity': qty,
            'entry_price': ep, 'exit_price': exit_p,
            'entry_cents': pos['entry_cents'], 'exit_cents': int(exit_p*100),
            'cost': round(cost,2), 'proceeds': round(proceeds,2), 'pnl': round(pnl,2),
            'pnl_pct': round(pnl/cost*100,1) if cost>0 else 0,
            'reason': labels.get(reason, reason),
            'entry_time': pos['entered_at'], 'exit_time': datetime.datetime.now().isoformat(),
            'signal_reason': pos.get('reason',''), 'win': pnl > 0,
        })
        if key in self.positions: del self.positions[key]
        self.logger.info(f"[PAPER] CLOSED {pos['ticker']} {pos['side'].upper()} | {labels.get(reason,reason)} | P&L ${pnl:+.2f} | bankroll=${self.bankroll:.2f}")
        self.notifier.send_trade_notification(
            f"PAPER CLOSED — {labels.get(reason,reason)}\n{pos['ticker']} {pos['side'].upper()}\n"
            f"Entry:{pos['entry_cents']}c Exit:{int(exit_p*100)}c\n"
            f"P&L: ${pnl:+.2f} ({round(pnl/cost*100,1) if cost>0 else 0:+.1f}%)\nPaper Bankroll: ${self.bankroll:.2f}"
        )
        self._save_state()

    # ── Performance ──────────────────────────────────────────────

    def get_performance(self):
        start = self.config['starting_bankroll']
        if not self.trade_log:
            return {'total_trades':0,'open_positions':len(self.positions),'bankroll':round(self.bankroll,2),
                    'starting':start,'total_pnl':0.0,'total_return':0.0,'win_rate':0.0,'wins':0,'losses':0,
                    'avg_pnl':0.0,'best_trade':0.0,'worst_trade':0.0,
                    'daily_pnl':round(self.bankroll-self._daily_start_bankroll,2),'daily_trades':self._daily_trades}
        pnls  = [t['pnl'] for t in self.trade_log]
        wins  = [t for t in self.trade_log if t['win']]
        return {
            'total_trades':len(self.trade_log),'open_positions':len(self.positions),
            'bankroll':round(self.bankroll,2),'starting':start,
            'total_pnl':round(sum(pnls),2),'total_return':round((self.bankroll-start)/start*100,2),
            'win_rate':round(len(wins)/len(self.trade_log)*100,1),
            'wins':len(wins),'losses':len(self.trade_log)-len(wins),
            'avg_pnl':round(sum(pnls)/len(pnls),2),'best_trade':round(max(pnls),2),'worst_trade':round(min(pnls),2),
            'daily_pnl':round(self.bankroll-self._daily_start_bankroll,2),'daily_trades':self._daily_trades,
        }

    def get_recent_trades(self, n=10):
        return self.trade_log[-n:]

    def get_open_positions(self):
        return dict(self.positions)

    def reset(self, new_bankroll=None):
        self.bankroll    = new_bankroll or self.config['starting_bankroll']
        self.positions   = {}; self.trade_log = []; self.trade_count = 0
        self._daily_trades = 0; self._daily_halted = False
        self._daily_start_bankroll = self.bankroll
        self._save_state()
        self.logger.info(f"[PAPER] Reset. Bankroll: ${self.bankroll:.2f}")

    def update_config(self, updates):
        old = dict(self.config)
        self.config.update(updates)
        changed = {k: {'from': old.get(k), 'to': v} for k, v in updates.items() if old.get(k) != v}
        self._save_state()
        return changed

    def get_config(self):
        return dict(self.config)

    # ── Analysis (mirrors real Trader) ──────────────────────────

    def _analyze_market(self, market, yes_bid, no_bid):
        ticker = market.get('ticker')
        title  = market.get('title', ticker)
        cfg    = self.config
        if not ticker: return None
        yb = max(0.01, min(0.99, yes_bid))
        nb = max(0.01, min(0.99, no_bid))
        ya = max(yb, round(1.0-nb, 4))
        na = max(nb, round(1.0-yb, 4))
        sp = ya - yb
        mp = (yb + ya) / 2.0
        tb = yb + nb
        ag = max(0.0, round(1.0-tb, 4))
        if tb < 0.10: return None

        signal = False; ss = sd = sp_ = sc = sr = None; sg = 0.0
        at=cfg['stat_arb_threshold']; vt=cfg['volatility_threshold']
        hp=cfg['high_prob_threshold']; hm=cfg['high_prob_max_entry']

        if ag > at:
            signal=True; sd='yes' if yb<=nb else 'no'
            sp_=ya if sd=='yes' else na; sc=max(1,min(99,int(sp_*100)))
            sg=min(ag/0.10,1.0); sr=f"Arb gap {ag:.3f}"
        elif sp > vt:
            if mp < (1-hp):
                signal=True; sd='yes'; sp_=ya; sc=max(1,min(99,int(ya*100)))
                sg=min(sp/0.10,1.0); sr=f"Wide spread, cheap YES"
            elif mp > hp:
                signal=True; sd='no'; sp_=na; sc=max(1,min(99,int(na*100)))
                sg=min(sp/0.10,1.0); sr=f"Wide spread, exp YES"
        elif mp >= hp or mp <= (1-hp):
            side_='yes' if mp<=(1-hp) else 'no'
            ep=ya if side_=='yes' else na; ec=max(1,min(99,int(ep*100)))
            if ec <= int(hm*100):
                signal=True; sd=side_; sp_=ep; sc=ec
                sg=abs(mp-0.5)*2; sr=f"High-prob {side_.upper()} at {mp:.0%}"

        ns=nc=0.0; nsm="Not checked"; nv=False
        if signal and cfg.get('news_enabled', True):
            try:
                ns,nc,nsm = self.news.get_sentiment_for_market(ticker)
                if nc>=cfg['news_confidence_min'] and ns<=cfg['news_veto_threshold']:
                    signal=False; sr=f"Vetoed: {nsm}"; nv=True
                elif nc>=cfg['news_confidence_min'] and ns>=cfg['news_boost_threshold']:
                    sg=min(sg*1.5,1.0); sr+=f" | News: {nsm}"
            except Exception: pass

        ac=min(ag/max(at,0.001),1.0); vc=min(sp/max(vt,0.001),1.0)
        return {
            'ticker':ticker,'title':title,'yes_bid':round(yb,3),'yes_ask':round(ya,3),
            'no_bid':round(nb,3),'no_ask':round(na,3),'spread':round(sp,3),'mid_price':round(mp,3),
            'arb_gap':round(ag,3),'arb_threshold':at,'vol_threshold':vt,
            'arb_closeness_pct':round(ac*100,1),'vol_closeness_pct':round(vc*100,1),
            'closest_to_threshold':round(max(ac,vc),3),
            'signal':signal,'signal_side':sd,'signal_strength':round(sg,3),
            'signal_price_dollars':sp_,'signal_price_cents':sc,'signal_reason':sr,
            'news_score':round(ns,3),'news_confidence':round(nc,3),'news_summary':nsm,'news_vetoed':nv,
        }

    def _kelly_size(self, strength, price):
        cfg=self.config
        if price<=0 or price>=1: return 0
        wp=max(0.51,min(0.75,0.50+strength*0.20))
        b=(1.0-price)/price; k=(wp*b-(1-wp))/b
        if k<=cfg['kelly_min_edge']: return 0
        f=min(k*cfg['kelly_scaling'],cfg['kelly_max_fraction'])
        return max(0,int(self.bankroll*f/price))

    def _fetch_all_markets(self):
        all_markets=[]; cursor=None; page=0
        while page<20:
            try:
                r=self.api.fetch_market_data(limit=200,cursor=cursor,status='open')
                if not r or 'markets' not in r: break
                b=r.get('markets',[])
                if not b: break
                all_markets.extend(b); page+=1; cursor=r.get('cursor')
                if not cursor: break
            except Exception as e:
                self.logger.error(f"[PAPER] fetch: {e}"); break
        return all_markets

    def _extract_prices(self, market):
        yb=nb=None
        for f in ['yes_bid_dollars','yes_ask_dollars']:
            v=market.get(f)
            if v is not None:
                try:
                    fv=float(v)
                    if 0<fv<1: yb=fv; break
                except Exception: pass
        if not yb:
            for f in ['yes_bid','yes_price','yes_ask']:
                v=market.get(f)
                if v is not None:
                    try:
                        fv=float(v); yb=fv/100.0 if fv>1 else fv
                        if 0<yb<1: break
                    except Exception: pass
        for f in ['no_bid_dollars','no_ask_dollars']:
            v=market.get(f)
            if v is not None:
                try:
                    fv=float(v)
                    if 0<fv<1: nb=fv; break
                except Exception: pass
        if not nb:
            for f in ['no_bid','no_price','no_ask']:
                v=market.get(f)
                if v is not None:
                    try:
                        fv=float(v); nb=fv/100.0 if fv>1 else fv
                        if 0<nb<1: break
                    except Exception: pass
        if yb and not nb: nb=round(1.0-yb,4)
        if yb and (yb<=0 or yb>=1): yb=None
        if nb and (nb<=0 or nb>=1): nb=None
        return yb,nb

    def _is_too_far_out(self, market):
        expiry=(market.get('expiration_time') or market.get('close_time') or market.get('expected_expiration_time'))
        if not expiry: return False
        try:
            if isinstance(expiry,str):
                ed=datetime.datetime.fromisoformat(expiry.replace('Z','+00:00'))
                now=datetime.datetime.now(datetime.timezone.utc)
            else:
                ed=datetime.datetime.fromtimestamp(expiry); now=datetime.datetime.now()
            return (ed-now).days>self.config['max_days_to_expiry']
        except Exception: return False

    def _reset_daily_if_needed(self):
        today=datetime.date.today()
        if today!=self._daily_reset_date:
            self._daily_reset_date=today; self._daily_trades=0
            self._daily_halted=False; self._daily_start_bankroll=self.bankroll

    def _is_daily_loss_exceeded(self):
        if self._daily_start_bankroll<=0: return False
        return ((self._daily_start_bankroll-self.bankroll)/self._daily_start_bankroll)>=self.config['max_daily_loss_pct']

    def get_watchlist(self):
        return self.watchlist

    def _save_state(self):
        try:
            with open(PAPER_STATE_FILE,'w') as f:
                json.dump({'bankroll':self.bankroll,'positions':self.positions,'trade_log':self.trade_log,
                           'trade_count':self.trade_count,'config':self.config,
                           'saved_at':datetime.datetime.now().isoformat()},f,indent=2)
        except Exception as e:
            self.logger.error(f"[PAPER] Save failed: {e}")

    def _load_state(self):
        try:
            if os.path.exists(PAPER_STATE_FILE):
                with open(PAPER_STATE_FILE) as f:
                    s=json.load(f)
                self.bankroll=s.get('bankroll',self.bankroll)
                self.positions=s.get('positions',{})
                self.trade_log=s.get('trade_log',[])
                self.trade_count=s.get('trade_count',0)
                self.config.update(s.get('config',{}))
        except Exception as e:
            self.logger.warning(f"[PAPER] Load failed: {e}")