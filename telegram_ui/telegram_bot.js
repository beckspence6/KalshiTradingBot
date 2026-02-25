require('dotenv').config();
const TelegramBot = require('node-telegram-bot-api');
const http = require('http');

const BOT_INTERFACE_URL = `http://localhost:${process.env.INTERFACE_PORT || 3001}`;

function callBotInterface(method, endpoint, body = null) {
    return new Promise((resolve, reject) => {
        const url = new URL(BOT_INTERFACE_URL + endpoint);
        const options = {
            hostname: url.hostname, port: url.port,
            path: url.pathname, method,
            headers: { 'Content-Type': 'application/json' }
        };
        const req = http.request(options, (res) => {
            let data = '';
            res.on('data', chunk => { data += chunk; });
            res.on('end', () => {
                try { resolve(JSON.parse(data)); }
                catch (e) { reject(new Error(`Parse failed: ${data}`)); }
            });
        });
        req.on('error', reject);
        req.setTimeout(10000, () => { req.destroy(); reject(new Error('Timeout')); });
        if (body) req.write(JSON.stringify(body));
        req.end();
    });
}

// ── Paper config setting definitions ────────────────────────────
// key: [label, type, description]
const PAPER_CONFIG_FIELDS = {
    stat_arb_threshold:       ['Stat Arb Threshold',       'float', 'Gap needed between yes+no bids (e.g. 0.02)'],
    volatility_threshold:     ['Volatility Threshold',     'float', 'Spread needed to trigger vol strategy (e.g. 0.03)'],
    high_prob_threshold:      ['High-Prob Threshold',      'float', 'Min probability to trigger high-prob capture (e.g. 0.85)'],
    high_prob_max_entry:      ['High-Prob Max Entry',      'float', 'Max price to pay for high-prob trade (e.g. 0.92)'],
    take_profit_pct:          ['Take Profit %',            'float', 'Close position at this gain (e.g. 0.15 = 15%)'],
    stop_loss_pct:            ['Stop Loss %',              'float', 'Close position at this loss (e.g. 0.10 = 10%)'],
    trailing_stop_activation: ['Trailing Activation',      'float', 'Gain needed to activate trailing stop (e.g. 0.08)'],
    trailing_stop_distance:   ['Trailing Distance',        'float', 'Trail this far below peak (e.g. 0.05)'],
    max_hold_hours:           ['Max Hold Hours',           'int',   'Close position after this many hours (e.g. 72)'],
    max_positions:            ['Max Open Positions',       'int',   'Max simultaneous positions (e.g. 3)'],
    max_daily_trades:         ['Max Daily Trades',         'int',   'Hard limit per day (e.g. 10)'],
    max_daily_loss_pct:       ['Daily Loss Circuit Breaker','float','Halt if down this % today (e.g. 0.15)'],
    kelly_scaling:            ['Kelly Scaling Factor',     'float', '0.25 = quarter-Kelly, conservative (e.g. 0.25)'],
    kelly_max_fraction:       ['Kelly Max Fraction',       'float', 'Cap per-trade bankroll fraction (e.g. 0.20)'],
    max_position_pct:         ['Max Position %',           'float', 'Fallback if Kelly returns 0 (e.g. 0.20)'],
    news_enabled:             ['News Sentiment',           'bool',  'Enable news veto/boost (true/false)'],
    max_days_to_expiry:       ['Max Days to Expiry',       'int',   'Skip markets expiring further than this (e.g. 90)'],
    starting_bankroll:        ['Starting Bankroll $',      'float', 'Paper bankroll starting amount (e.g. 100)'],
};

class KalshiTelegramBot {
    constructor(token) {
        this.bot = new TelegramBot(token, { polling: true });
        // Track what setting a user is currently editing
        this._pendingEdit = {}; // chatId -> { field, label }
        this.setupCommands();
        this.setupCallbacks();
        this.setupTextListener();
        console.log('Kalshi Telegram Bot started successfully!');
    }

    setupCommands() {
        this.bot.onText(/\/start/,         msg => this.handleStartCommand(msg.chat.id));
        this.bot.onText(/\/status/,        msg => this.handleStatusCommand(msg.chat.id));
        this.bot.onText(/\/positions/,     msg => this.handlePositionsCommand(msg.chat.id));
        this.bot.onText(/\/balance/,       msg => this.handleBalanceCommand(msg.chat.id));
        this.bot.onText(/\/start_trading/, msg => this.handleStartTradingCommand(msg.chat.id));
        this.bot.onText(/\/stop_trading/,  msg => this.handleStopTradingCommand(msg.chat.id));
        this.bot.onText(/\/settings/,      msg => this.handleSettingsCommand(msg.chat.id));
        this.bot.onText(/\/performance/,   msg => this.handlePerformanceCommand(msg.chat.id));
        this.bot.onText(/\/watchlist/,     msg => this.handleWatchlistCommand(msg.chat.id));
        this.bot.onText(/\/btc/,           msg => this.handleBtcStatusCommand(msg.chat.id));
        this.bot.onText(/\/paper/,         msg => this.handlePaperCommand(msg.chat.id));
        this.bot.onText(/\/live/,          msg => this.handleLiveCommand(msg.chat.id));
        this.bot.onText(/\/paper_perf/,    msg => this.handlePaperPerfCommand(msg.chat.id));
        this.bot.onText(/\/paper_trades/,  msg => this.handlePaperTradesCommand(msg.chat.id));
        this.bot.onText(/\/paper_config/,  msg => this.handlePaperConfigCommand(msg.chat.id));
        this.bot.onText(/\/paper_reset/,   msg => this.handlePaperResetCommand(msg.chat.id));
        this.bot.onText(/\/help/,          msg => this.handleHelpCommand(msg.chat.id));
    }

    setupCallbacks() {
        this.bot.on('callback_query', async (cq) => {
            const action = cq.data;
            const chatId = cq.message.chat.id;
            this.bot.answerCallbackQuery(cq.id).catch(() => {});

            // ── Mode toggles ──────────────────────────────────
            if (action === 'enable_paper') return this.handlePaperCommand(chatId);
            if (action === 'enable_live')  return this.handleLiveCommand(chatId);

            // ── Paper config editing ──────────────────────────
            if (action.startsWith('edit_')) {
                const field = action.replace('edit_', '');
                if (PAPER_CONFIG_FIELDS[field]) {
                    const [label] = PAPER_CONFIG_FIELDS[field];
                    this._pendingEdit[chatId] = { field, label };
                    this.bot.sendMessage(chatId,
                        `Setting: ${label}\n\nSend me the new value now.\n` +
                        `(${PAPER_CONFIG_FIELDS[field][2]})`
                    );
                }
                return;
            }

            // ── Paper reset confirm ───────────────────────────
            if (action.startsWith('reset_paper_')) {
                const br = parseFloat(action.replace('reset_paper_', ''));
                await callBotInterface('POST', '/api/paper-reset', { bankroll: br });
                this.bot.sendMessage(chatId, `Paper trading reset. New bankroll: $${br.toFixed(2)}`);
                return;
            }

            // ── Standard commands ─────────────────────────────
            const map = {
                status: () => this.handleStatusCommand(chatId),
                balance: () => this.handleBalanceCommand(chatId),
                positions: () => this.handlePositionsCommand(chatId),
                performance: () => this.handlePerformanceCommand(chatId),
                start_trading: () => this.handleStartTradingCommand(chatId),
                stop_trading: () => this.handleStopTradingCommand(chatId),
                settings: () => this.handleSettingsCommand(chatId),
                watchlist: () => this.handleWatchlistCommand(chatId),
                btc_status: () => this.handleBtcStatusCommand(chatId),
                paper_perf: () => this.handlePaperPerfCommand(chatId),
                paper_config: () => this.handlePaperConfigCommand(chatId),
                help: () => this.handleHelpCommand(chatId),
            };
            if (map[action]) map[action]();
        });
    }

    setupTextListener() {
        // Handle replies when user is editing a paper config value
        this.bot.on('message', (msg) => {
            const chatId = msg.chat.id;
            const text   = msg.text || '';

            // Skip commands
            if (text.startsWith('/')) return;

            const pending = this._pendingEdit[chatId];
            if (!pending) return;

            const { field, label } = pending;
            const [, type] = PAPER_CONFIG_FIELDS[field];

            let value;
            if (type === 'bool') {
                value = (text.toLowerCase() === 'true' || text === '1');
            } else if (type === 'int') {
                value = parseInt(text);
            } else {
                value = parseFloat(text);
            }

            if (isNaN(value) && type !== 'bool') {
                this.bot.sendMessage(chatId, `Invalid value. Please send a number.`);
                return;
            }

            delete this._pendingEdit[chatId];

            callBotInterface('POST', '/api/paper-config', { [field]: value })
                .then(() => {
                    this.bot.sendMessage(chatId,
                        `Updated: ${label} = ${value}\n\nUse /paper_config to see all settings.`
                    );
                })
                .catch(e => {
                    this.bot.sendMessage(chatId, `Failed to update: ${e.message}`);
                });
        });
    }

    // ─────────────────────────────────────────────
    // Mode Commands
    // ─────────────────────────────────────────────

    async handlePaperCommand(chatId) {
        try {
            await callBotInterface('POST', '/api/paper-mode', { enabled: true });
            this.bot.sendMessage(chatId,
                'PAPER TRADING MODE ENABLED\n\n' +
                'The bot is now simulating trades with fake money.\n' +
                'Real orders will NOT be placed.\n\n' +
                'Paper bankroll is tracked independently.\n' +
                'BTC cycle trader continues running on real money.\n\n' +
                '/paper_config — adjust strategy settings\n' +
                '/paper_perf  — view paper performance\n' +
                '/paper_trades — recent paper trades\n' +
                '/live — switch back to live trading'
            );
        } catch (e) {
            this.bot.sendMessage(chatId, `Error: ${e.message}`);
        }
    }

    async handleLiveCommand(chatId) {
        try {
            await callBotInterface('POST', '/api/paper-mode', { enabled: false });
            this.bot.sendMessage(chatId,
                'LIVE TRADING MODE ENABLED\n\n' +
                'The bot is now placing real trades.\n' +
                'Paper trading is paused — your paper results are saved.\n\n' +
                '/paper — switch back to paper mode'
            );
        } catch (e) {
            this.bot.sendMessage(chatId, `Error: ${e.message}`);
        }
    }

    // ─────────────────────────────────────────────
    // Paper Trading Commands
    // ─────────────────────────────────────────────

    async handlePaperPerfCommand(chatId) {
        try {
            const perf = await callBotInterface('GET', '/api/paper-performance');

            if (perf.error) {
                this.bot.sendMessage(chatId, 'No paper trading data yet. Enable paper mode and let it run.');
                return;
            }

            const returnSign = perf.total_return >= 0 ? '+' : '';
            const pnlSign    = perf.total_pnl    >= 0 ? '+' : '';
            const daySign    = perf.daily_pnl    >= 0 ? '+' : '';

            const equityBar = this._progressBar(
                Math.min(100, Math.max(0, 50 + (perf.total_return || 0)))
            );

            let message =
                'PAPER TRADING PERFORMANCE\n\n' +
                `Bankroll:     $${perf.bankroll}  (started $${perf.starting})\n` +
                `Total P&L:    ${pnlSign}$${perf.total_pnl}\n` +
                `Total Return: ${returnSign}${perf.total_return}%\n` +
                `Equity:  ${equityBar}\n\n` +
                `Today P&L:    ${daySign}$${perf.daily_pnl}\n` +
                `Today Trades: ${perf.daily_trades}\n\n` +
                `Total Trades: ${perf.total_trades}\n` +
                `Win Rate:     ${perf.win_rate}%\n` +
                `Wins:         ${perf.wins}\n` +
                `Losses:       ${perf.losses}\n` +
                `Avg P&L:      $${perf.avg_pnl}\n` +
                `Best Trade:   +$${perf.best_trade}\n` +
                `Worst Trade:  -$${Math.abs(perf.worst_trade)}\n` +
                `Open Now:     ${perf.open_positions} positions\n\n` +
                `Use /paper_trades to see recent trades.\n` +
                `Use /paper_config to adjust strategy.`;

            const kb = {
                reply_markup: {
                    inline_keyboard: [[
                        { text: 'Recent Trades', callback_data: 'paper_perf' },
                        { text: 'Config',        callback_data: 'paper_config' }
                    ]]
                }
            };

            this.bot.sendMessage(chatId, message, kb);
        } catch (e) {
            this.bot.sendMessage(chatId, `Error: ${e.message}`);
        }
    }

    async handlePaperTradesCommand(chatId) {
        try {
            const state = await callBotInterface('GET', '/api/paper-state');
            const log   = state.trade_log || [];

            if (log.length === 0) {
                this.bot.sendMessage(chatId, 'No paper trades closed yet.');
                return;
            }

            const recent = log.slice(-10).reverse();
            let message  = `PAPER TRADES — Last ${recent.length}\n\n`;

            recent.forEach((t, i) => {
                const pnlSign = t.pnl >= 0 ? '+' : '';
                const icon    = t.win ? 'WIN' : 'LOSS';
                message +=
                    `${i+1}. ${icon} ${t.ticker} ${t.side.toUpperCase()}\n` +
                    `   Entry:${t.entry_cents}c  Exit:${t.exit_cents}c\n` +
                    `   Qty:${t.quantity}  P&L: ${pnlSign}$${t.pnl} (${pnlSign}${t.pnl_pct}%)\n` +
                    `   Reason: ${t.reason}\n` +
                    `   ${new Date(t.exit_time).toLocaleString()}\n\n`;
            });

            this.bot.sendMessage(chatId, message);
        } catch (e) {
            this.bot.sendMessage(chatId, `Error: ${e.message}`);
        }
    }

    async handlePaperConfigCommand(chatId) {
        try {
            const config = await callBotInterface('GET', '/api/paper-config');

            if (!config || Object.keys(config).length === 0) {
                this.bot.sendMessage(chatId, 'No paper config loaded yet. Start the bot first.');
                return;
            }

            // Group settings into categories
            const groups = {
                'Strategy Triggers': ['stat_arb_threshold','volatility_threshold','high_prob_threshold','high_prob_max_entry'],
                'Position Sizing':   ['max_position_pct','kelly_scaling','kelly_max_fraction','kelly_min_edge'],
                'Exit Rules':        ['take_profit_pct','stop_loss_pct','trailing_stop_activation','trailing_stop_distance','max_hold_hours'],
                'Safety Limits':     ['max_positions','max_daily_trades','max_daily_loss_pct'],
                'Filters':           ['max_days_to_expiry','news_enabled'],
                'Bankroll':          ['starting_bankroll'],
            };

            let message = 'PAPER CONFIG — Tap any setting to edit\n\n';
            const buttons = [];

            Object.entries(groups).forEach(([group, keys]) => {
                message += `${group}:\n`;
                keys.forEach(key => {
                    if (key in config) {
                        const [label] = PAPER_CONFIG_FIELDS[key] || [key];
                        message += `  ${label}: ${config[key]}\n`;
                    }
                });
                message += '\n';

                // Two buttons per row for this group
                for (let i = 0; i < keys.length; i += 2) {
                    const row = [];
                    if (keys[i]   && PAPER_CONFIG_FIELDS[keys[i]])   row.push({ text: PAPER_CONFIG_FIELDS[keys[i]][0],   callback_data: `edit_${keys[i]}`   });
                    if (keys[i+1] && PAPER_CONFIG_FIELDS[keys[i+1]]) row.push({ text: PAPER_CONFIG_FIELDS[keys[i+1]][0], callback_data: `edit_${keys[i+1]}` });
                    if (row.length > 0) buttons.push(row);
                }
            });

            const kb = { reply_markup: { inline_keyboard: buttons } };
            this.bot.sendMessage(chatId, message, kb);
        } catch (e) {
            this.bot.sendMessage(chatId, `Error: ${e.message}`);
        }
    }

    async handlePaperResetCommand(chatId) {
        const message =
            'RESET PAPER TRADING\n\n' +
            'This will clear all paper positions and trade history.\n' +
            'Choose a starting bankroll:';

        const kb = {
            reply_markup: {
                inline_keyboard: [
                    [
                        { text: 'Reset $100',  callback_data: 'reset_paper_100' },
                        { text: 'Reset $500',  callback_data: 'reset_paper_500' },
                    ],
                    [
                        { text: 'Reset $1000', callback_data: 'reset_paper_1000' },
                        { text: 'Reset $50',   callback_data: 'reset_paper_50' },
                    ]
                ]
            }
        };
        this.bot.sendMessage(chatId, message, kb);
    }

    // ─────────────────────────────────────────────
    // Standard Commands
    // ─────────────────────────────────────────────

    handleStartCommand(chatId) {
        const message =
            'Kalshi Trading Bot\n\n' +
            '/status        — Bot status + mode\n' +
            '/balance       — Live account balance\n' +
            '/positions     — Open positions\n' +
            '/performance   — Live performance\n' +
            '/watchlist     — Market signals\n' +
            '/btc           — BTC cycle trader\n\n' +
            'Paper Trading:\n' +
            '/paper         — Enable paper mode\n' +
            '/live          — Enable live mode\n' +
            '/paper_perf    — Paper performance\n' +
            '/paper_trades  — Recent paper trades\n' +
            '/paper_config  — Adjust strategy settings\n' +
            '/paper_reset   — Reset paper bankroll\n\n' +
            '/start_trading — Start bot\n' +
            '/stop_trading  — Stop bot\n' +
            '/settings      — View settings\n' +
            '/help          — Full help';

        this.bot.sendMessage(chatId, message, {
            reply_markup: {
                inline_keyboard: [
                    [{ text: 'Status', callback_data: 'status' },       { text: 'Balance', callback_data: 'balance' }],
                    [{ text: 'Positions', callback_data: 'positions' },  { text: 'Watchlist', callback_data: 'watchlist' }],
                    [{ text: 'Enable Paper', callback_data: 'enable_paper' }, { text: 'Enable Live', callback_data: 'enable_live' }],
                    [{ text: 'Paper Perf', callback_data: 'paper_perf' }, { text: 'Paper Config', callback_data: 'paper_config' }],
                    [{ text: 'BTC Cycle', callback_data: 'btc_status' }, { text: 'Help', callback_data: 'help' }],
                    [{ text: 'Start Trading', callback_data: 'start_trading' }, { text: 'Stop Trading', callback_data: 'stop_trading' }],
                ]
            }
        });
    }

    async handleStatusCommand(chatId) {
        try {
            const [status, btc] = await Promise.all([
                callBotInterface('GET', '/api/status'),
                callBotInterface('GET', '/api/btc-status').catch(() => null)
            ]);

            const modeTag = status.paper_mode ? 'PAPER TRADING' : 'LIVE TRADING';
            const modeIcon = status.paper_mode ? '(no real money)' : '(real money)';

            let msg =
                `Bot Status\n\n` +
                `Mode:     ${modeTag} ${modeIcon}\n` +
                `Trading:  ${status.trading ? 'Active' : 'Inactive'}\n` +
                `Uptime:   ${status.uptime}\n` +
                `Trades:   ${status.tradesCount}\n\n`;

            if (status.paper_mode) {
                const perf = await callBotInterface('GET', '/api/paper-performance').catch(() => null);
                if (perf && !perf.error) {
                    const sign = perf.total_return >= 0 ? '+' : '';
                    msg +=
                        `Paper Bankroll: $${perf.bankroll}\n` +
                        `Paper Return:   ${sign}${perf.total_return}%\n` +
                        `Paper P&L:      ${sign}$${perf.total_pnl}\n` +
                        `Win Rate:       ${perf.win_rate}%\n\n`;
                }
                msg += 'Use /live to switch to real trading.\n';
            } else {
                msg += 'Use /paper to switch to paper trading.\n';
            }

            if (btc) {
                msg += `\nBTC Cycle: ${btc.running ? 'Running' : 'Stopped'} | ${btc.total_trades || 0} trades`;
            }

            this.bot.sendMessage(chatId, msg, {
                reply_markup: {
                    inline_keyboard: [[
                        { text: status.paper_mode ? 'Switch to Live' : 'Switch to Paper',
                          callback_data: status.paper_mode ? 'enable_live' : 'enable_paper' },
                        { text: 'Paper Perf', callback_data: 'paper_perf' }
                    ]]
                }
            });
        } catch (e) {
            this.bot.sendMessage(chatId, `Error: ${e.message}`);
        }
    }

    async handleBtcStatusCommand(chatId) {
        try {
            const btc = await callBotInterface('GET', '/api/btc-status');
            const pos = btc.position;
            let msg =
                'BTC 15-Min Cycle Trader\n\n' +
                `Status:       ${btc.running ? 'Running' : 'Stopped'}\n` +
                `Total Trades: ${btc.total_trades || 0}\n` +
                `Total Spent:  $${(btc.total_spent || 0).toFixed(2)}\n` +
                `Updated:      ${btc.updated_at || 'N/A'}\n\n` +
                'Rules: final 90s of cycle | 85c+ trigger | 1 contract\n\n';
            if (pos) {
                msg += `Last: BUY ${pos.side.toUpperCase()} @ ${pos.price}c on ${pos.ticker}\n${pos.placed_at}`;
            } else {
                msg += 'No trade placed yet this session.';
            }
            this.bot.sendMessage(chatId, msg);
        } catch (e) {
            this.bot.sendMessage(chatId, `Error: ${e.message}`);
        }
    }

    async handleBalanceCommand(chatId) {
        try {
            const b = await callBotInterface('GET', '/api/balance');
            if (b.error) return this.bot.sendMessage(chatId, `Error: ${b.error}`);
            this.bot.sendMessage(chatId,
                `Account Balance\n\nAvailable: $${Number(b.available).toFixed(2)}\n` +
                `Total Equity: $${Number(b.totalEquity).toFixed(2)}\n` +
                `Updated: ${new Date(b.timestamp).toLocaleString()}`
            );
        } catch (e) { this.bot.sendMessage(chatId, `Error: ${e.message}`); }
    }

    async handlePositionsCommand(chatId) {
        try {
            const positions = await callBotInterface('GET', '/api/positions');
            const list = Array.isArray(positions) ? positions : (positions.market_positions || []);
            if (list.length === 0) return this.bot.sendMessage(chatId, 'No open positions.');
            let msg = 'Open Positions\n\n';
            list.forEach((p, i) => {
                msg += `${i+1}. ${p.ticker || 'Unknown'}\n` +
                       `   Qty: ${p.position || 0} | ` +
                       `Value: $${((p.market_exposure_cents||0)/100).toFixed(2)}\n\n`;
            });
            this.bot.sendMessage(chatId, msg);
        } catch (e) { this.bot.sendMessage(chatId, `Error: ${e.message}`); }
    }

    async handlePerformanceCommand(chatId) {
        try {
            const p = await callBotInterface('GET', '/api/performance');
            if (p.error) return this.bot.sendMessage(chatId, `Error: ${p.error}`);
            this.bot.sendMessage(chatId,
                `Live Performance\n\nTrades: ${p.totalTrades||0}\nP&L: $${p.totalPnL||'0.00'}\n` +
                `Win Rate: ${p.winRate||0}%\nAvg Trade: $${p.avgTrade||'0.00'}\n` +
                `Best: $${p.bestTrade||'0.00'} | Worst: $${p.worstTrade||'0.00'}`
            );
        } catch (e) { this.bot.sendMessage(chatId, `Error: ${e.message}`); }
    }

    async handleStartTradingCommand(chatId) {
        try {
            this.bot.sendMessage(chatId, 'Starting bot...');
            const r = await callBotInterface('POST', '/api/start-trading');
            this.bot.sendMessage(chatId, r.success
                ? 'Bot started. Use /status to check mode.'
                : `Failed: ${r.error}`
            );
        } catch (e) { this.bot.sendMessage(chatId, `Error: ${e.message}`); }
    }

    async handleStopTradingCommand(chatId) {
        try {
            const r = await callBotInterface('POST', '/api/stop-trading');
            this.bot.sendMessage(chatId, r.success ? 'Trading stopped.' : `Failed: ${r.error}`);
        } catch (e) { this.bot.sendMessage(chatId, `Error: ${e.message}`); }
    }

    async handleSettingsCommand(chatId) {
        try {
            const [config, status] = await Promise.all([
                callBotInterface('GET', '/api/config'),
                callBotInterface('GET', '/api/status')
            ]);
            this.bot.sendMessage(chatId,
                `Settings\n\nMode: ${status.paper_mode ? 'PAPER' : 'LIVE'}\n\n` +
                `Live Bot:\n` +
                `  Arb Threshold:  ${(config.statArbitrageThreshold*100).toFixed(0)}c\n` +
                `  Vol Threshold:  ${(config.volatilityThreshold*100).toFixed(0)}c\n` +
                `  Stop Loss:      ${(config.stopLoss*100).toFixed(0)}%\n` +
                `  Trade Interval: ${config.tradeInterval}s\n\n` +
                `Paper Bot:\nUse /paper_config to view and edit all paper settings.`
            );
        } catch (e) { this.bot.sendMessage(chatId, `Error: ${e.message}`); }
    }

    async handleWatchlistCommand(chatId) {
        try {
            const data = await callBotInterface('GET', '/api/watchlist');
            if (!data.markets || data.markets.length === 0) {
                return this.bot.sendMessage(chatId, 'No watchlist data yet. Start trading first.');
            }
            const mode    = data.mode === 'paper' ? '[PAPER] ' : '[LIVE] ';
            const markets = data.markets.slice(0, 10);
            const sigs    = data.markets.filter(m => m.signal).length;
            let msg = `${mode}Watchlist — ${data.updated_at || ''}\n${data.markets.length} analyzed | ${sigs} signals\n\n`;
            markets.forEach((m, i) => {
                const tag = m.signal
                    ? `SIGNAL: BUY ${m.signal_side.toUpperCase()}`
                    : m.news_vetoed ? 'VETOED' : 'Watching';
                msg +=
                    `${i+1}. ${m.ticker}  ${tag}\n` +
                    `   YES ${(m.yes_bid*100).toFixed(0)}c/${(m.yes_ask*100).toFixed(0)}c  ` +
                    `NO ${(m.no_bid*100).toFixed(0)}c/${(m.no_ask*100).toFixed(0)}c\n` +
                    `   Mid:${(m.mid_price*100).toFixed(0)}c  Spread:${(m.spread*100).toFixed(1)}c\n` +
                    (m.signal ? `   ${m.signal_reason}\n` : '') + '\n';
            });
            if (data.markets.length > 10) msg += `...and ${data.markets.length - 10} more.\n`;
            this.bot.sendMessage(chatId, msg);
        } catch (e) { this.bot.sendMessage(chatId, `Error: ${e.message}`); }
    }

    handleHelpCommand(chatId) {
        this.bot.sendMessage(chatId,
            'HELP\n\n' +
            'MODE CONTROL:\n' +
            '/paper        — Switch to paper trading (safe testing)\n' +
            '/live         — Switch to live trading (real money)\n\n' +
            'PAPER TRADING:\n' +
            '/paper_perf   — Full paper performance stats\n' +
            '/paper_trades — Last 10 paper trades with P&L\n' +
            '/paper_config — View + edit all strategy settings\n' +
            '/paper_reset  — Reset paper bankroll\n\n' +
            'In /paper_config, tap any setting button then send\n' +
            'the new value as a message. Changes apply instantly.\n\n' +
            'LIVE INFO:\n' +
            '/status       — Current mode + bot status\n' +
            '/balance      — Real account balance\n' +
            '/positions    — Real open positions\n' +
            '/performance  — Real trade performance\n' +
            '/watchlist    — Markets being analyzed\n' +
            '/btc          — BTC 15-min cycle trader\n\n' +
            'STRATEGIES:\n' +
            '1. Stat Arbitrage — yes+no bid gap\n' +
            '2. Volatility     — wide spread at extremes\n' +
            '3. High-Prob      — 85%+ contracts\n' +
            '4. News Sentiment — RSS veto/boost\n' +
            '5. BTC Cycle      — last 90s of 15-min cycle\n\n' +
            'BTC cycle always runs on REAL money regardless of mode.'
        );
    }

    _progressBar(pct) {
        const n = Math.round(Math.min(Math.max(pct||0,0),100) / 10);
        return '[' + '='.repeat(n) + '.'.repeat(10-n) + ']';
    }
}

module.exports = KalshiTelegramBot;

if (require.main === module) {
    const token = process.env.TELEGRAM_BOT_TOKEN;
    if (!token) { console.error('TELEGRAM_BOT_TOKEN required'); process.exit(1); }
    new KalshiTelegramBot(token);
}