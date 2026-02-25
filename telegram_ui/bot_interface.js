require('dotenv').config();
const express   = require('express');
const WebSocket = require('ws');
const { spawn } = require('child_process');
const path      = require('path');
const fs        = require('fs');

const SRC_DIR = path.join(__dirname, '../src');

class BotInterface {
    constructor(pythonBotPath, port = 3001) {
        this.pythonBotPath = pythonBotPath;
        this.port          = port;
        this.app           = express();
        this.server        = null;
        this.wss           = null;
        this.pythonProcess = null;
        this.clients       = new Set();
        this.startTime     = null;
        this.tradeCount    = 0;
        this.setupExpress();
        this.setupWebSocket();
    }

    readJson(filename, fallback = {}) {
        try {
            const p = path.join(SRC_DIR, filename);
            if (fs.existsSync(p)) return JSON.parse(fs.readFileSync(p, 'utf8'));
        } catch (e) { console.error(`Error reading ${filename}:`, e.message); }
        return fallback;
    }

    writeJson(filename, data) {
        fs.writeFileSync(path.join(SRC_DIR, filename), JSON.stringify(data, null, 2));
    }

    setupExpress() {
        this.app.use(express.json());
        this.app.use((req, res, next) => {
            res.header('Access-Control-Allow-Origin', '*');
            res.header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS');
            res.header('Access-Control-Allow-Headers', 'Origin, X-Requested-With, Content-Type, Accept');
            if (req.method === 'OPTIONS') return res.sendStatus(200);
            next();
        });

        // ── Health ────────────────────────────────────────────
        this.app.get('/health', (req, res) => res.json({
            status: 'healthy', timestamp: new Date().toISOString(),
            pythonBot: this.pythonProcess ? 'running' : 'stopped'
        }));

        // ── Bot status ────────────────────────────────────────
        this.app.get('/api/status', (req, res) => {
            const pm = this.readJson('paper_mode.json', { paper_mode: false });
            res.json({
                trading:      this.pythonProcess !== null,
                lastUpdate:   new Date().toISOString(),
                uptime:       this.getUptime(),
                apiConnected: true,
                paper_mode:   pm.paper_mode || false,
                activeStrategies: ['Stat Arb', 'Volatility', 'High-Prob', 'News Sentiment', 'BTC 15-Min'],
                tradesCount: this.tradeCount
            });
        });

        // ── Paper mode toggle ─────────────────────────────────
        this.app.post('/api/paper-mode', (req, res) => {
            try {
                const { enabled } = req.body;
                this.writeJson('paper_mode.json', {
                    paper_mode: enabled,
                    set_at: new Date().toISOString()
                });
                res.json({ success: true, paper_mode: enabled });
                this.broadcastToClients({ type: 'mode_changed', paper_mode: enabled });
            } catch (e) {
                res.status(500).json({ success: false, error: e.message });
            }
        });

        this.app.get('/api/paper-mode', (req, res) => {
            const pm = this.readJson('paper_mode.json', { paper_mode: false });
            res.json(pm);
        });

        // ── Paper performance ─────────────────────────────────
        this.app.get('/api/paper-performance', (req, res) => {
            res.json(this.readJson('paper_perf.json', { error: 'No paper data yet' }));
        });

        // ── Paper state (positions + recent trades) ───────────
        this.app.get('/api/paper-state', (req, res) => {
            res.json(this.readJson('paper_state.json', { positions: {}, trade_log: [] }));
        });

        // ── Paper config get/set ──────────────────────────────
        this.app.get('/api/paper-config', (req, res) => {
            const state = this.readJson('paper_state.json', {});
            res.json(state.config || {});
        });

        this.app.post('/api/paper-config', (req, res) => {
            try {
                const updates = req.body;
                const state   = this.readJson('paper_state.json', {});
                state.config  = Object.assign(state.config || {}, updates);
                this.writeJson('paper_state.json', state);
                res.json({ success: true, config: state.config });
                this.broadcastToClients({ type: 'paper_config_updated', config: state.config });
            } catch (e) {
                res.status(500).json({ success: false, error: e.message });
            }
        });

        // ── Paper reset ───────────────────────────────────────
        this.app.post('/api/paper-reset', (req, res) => {
            try {
                const { bankroll } = req.body;
                const br = parseFloat(bankroll) || 100.00;
                this.writeJson('paper_state.json', {
                    bankroll: br, positions: {}, trade_log: [], trade_count: 0,
                    config: { starting_bankroll: br },
                    saved_at: new Date().toISOString()
                });
                res.json({ success: true, bankroll: br });
            } catch (e) {
                res.status(500).json({ success: false, error: e.message });
            }
        });

        // ── Watchlist ─────────────────────────────────────────
        this.app.get('/api/watchlist', (req, res) => {
            res.json(this.readJson('watchlist.json', { updated_at: null, markets: [] }));
        });

        // ── BTC status ────────────────────────────────────────
        this.app.get('/api/btc-status', (req, res) => {
            res.json(this.readJson('btc_status.json', {
                running: false, total_trades: 0, total_spent: 0, position: null, updated_at: null
            }));
        });

        // ── Live data via api_helper.py ───────────────────────
        this.app.get('/api/balance', async (req, res) => {
            try { res.json(await this.callPythonScript('get_balance')); }
            catch (e) { res.status(500).json({ error: e.message }); }
        });

        this.app.get('/api/positions', async (req, res) => {
            try { res.json(await this.callPythonScript('get_positions')); }
            catch (e) { res.status(500).json({ error: e.message }); }
        });

        this.app.get('/api/performance', async (req, res) => {
            try { res.json(await this.callPythonScript('get_performance')); }
            catch (e) { res.status(500).json({ error: e.message }); }
        });

        // ── Trading control ───────────────────────────────────
        this.app.post('/api/start-trading', (req, res) => {
            try {
                this.startPythonBot();
                res.json({ success: true });
                this.broadcastToClients({ type: 'trading_started', timestamp: new Date().toISOString() });
            } catch (e) { res.status(500).json({ success: false, error: e.message }); }
        });

        this.app.post('/api/stop-trading', (req, res) => {
            try {
                this.stopPythonBot();
                res.json({ success: true });
                this.broadcastToClients({ type: 'trading_stopped', timestamp: new Date().toISOString() });
            } catch (e) { res.status(500).json({ success: false, error: e.message }); }
        });

        // ── Config (live trader) ──────────────────────────────
        this.app.get('/api/config', (req, res) => {
            res.json({
                maxPositionSize:        parseFloat(process.env.MAX_POSITION_SIZE_PERCENTAGE) || 0.10,
                stopLoss:               parseFloat(process.env.STOP_LOSS_PERCENTAGE)         || 0.05,
                statArbitrageThreshold: parseFloat(process.env.STAT_ARBITRAGE_THRESHOLD)     || 0.02,
                volatilityThreshold:    parseFloat(process.env.VOLATILITY_THRESHOLD)         || 0.03,
                tradeInterval:          parseInt(process.env.TRADE_INTERVAL_SECONDS)         || 150
            });
        });
    }

    callPythonScript(command) {
        return new Promise((resolve, reject) => {
            const proc = spawn('python3', [path.join(SRC_DIR, 'api_helper.py'), command]);
            let out = '', err = '';
            proc.stdout.on('data', d => { out += d.toString(); });
            proc.stderr.on('data', d => { err += d.toString(); });
            proc.on('close', code => {
                if (code === 0) {
                    try { resolve(JSON.parse(out)); }
                    catch (e) { reject(new Error(`Parse failed: ${out}`)); }
                } else {
                    reject(new Error(err || `Exit code ${code}`));
                }
            });
        });
    }

    setupWebSocket() {
        this.server = this.app.listen(this.port, '0.0.0.0', () => {
            console.log(`Bot interface server running on port ${this.port}`);
        });
        this.wss = new WebSocket.Server({ server: this.server });
        this.wss.on('connection', (ws) => {
            this.clients.add(ws);
            ws.on('close', () => this.clients.delete(ws));
            ws.send(JSON.stringify({ type: 'status', data: { trading: this.pythonProcess !== null } }));
        });
    }

    broadcastToClients(message) {
        const s = JSON.stringify(message);
        this.clients.forEach(c => { if (c.readyState === WebSocket.OPEN) c.send(s); });
    }

    startPythonBot() {
        if (this.pythonProcess) { console.log('Already running'); return; }
        console.log('Starting Python bot...');
        this.pythonProcess = spawn('python3', [this.pythonBotPath], {
            cwd: path.dirname(this.pythonBotPath), stdio: ['pipe', 'pipe', 'pipe']
        });
        const onData = (data) => {
            const out = data.toString();
            console.log('Python bot:', out);
            if (out.includes('Order confirmed') || out.includes('BTC trade confirmed')) this.tradeCount++;
            this.broadcastToClients({ type: 'bot_output', data: out, timestamp: new Date().toISOString() });
        };
        this.pythonProcess.stdout.on('data', onData);
        this.pythonProcess.stderr.on('data', onData);
        this.pythonProcess.on('close', (code) => {
            console.log(`Python bot exited ${code}`);
            this.pythonProcess = null;
            this.broadcastToClients({ type: 'bot_stopped', code, timestamp: new Date().toISOString() });
        });
        this.startTime = new Date();
    }

    stopPythonBot() {
        if (!this.pythonProcess) return;
        this.pythonProcess.kill('SIGTERM');
        setTimeout(() => { if (this.pythonProcess) this.pythonProcess.kill('SIGKILL'); }, 5000);
    }

    getUptime() {
        if (!this.startTime) return '0s';
        const s = Math.floor((Date.now() - this.startTime) / 1000);
        const m = Math.floor(s / 60), h = Math.floor(m / 60);
        if (h > 0) return `${h}h ${m % 60}m`;
        if (m > 0) return `${m}m ${s % 60}s`;
        return `${s}s`;
    }

    close() {
        this.stopPythonBot();
        if (this.server) this.server.close();
        if (this.wss)    this.wss.close();
    }
}

module.exports = BotInterface;

if (require.main === module) {
    const pythonBotPath = process.env.PYTHON_BOT_PATH || path.join(SRC_DIR, 'main.py');
    const port          = process.env.INTERFACE_PORT  || 3001;
    const bi            = new BotInterface(pythonBotPath, port);
    process.on('SIGINT', () => { bi.close(); process.exit(0); });
}