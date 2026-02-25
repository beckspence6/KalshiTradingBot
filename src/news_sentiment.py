import feedparser
import logging
import time
import datetime
from textblob import TextBlob

logger = logging.getLogger(__name__)

# Free RSS feeds covering everything Kalshi trades
NEWS_FEEDS = {
    'fed_economy': [
        'https://feeds.feedburner.com/fedwatch',
        'https://www.federalreserve.gov/feeds/press_all.xml',
        'https://feeds.reuters.com/reuters/businessNews',
        'https://feeds.reuters.com/reuters/topNews',
    ],
    'crypto': [
        'https://feeds.reuters.com/reuters/technologyNews',
        'https://cryptonews.com/news/feed/',
        'https://cointelegraph.com/rss',
        'https://coindesk.com/arc/outboundfeeds/rss/',
    ],
    'markets': [
        'https://feeds.reuters.com/reuters/businessNews',
        'https://feeds.marketwatch.com/marketwatch/topstories/',
        'https://feeds.finance.yahoo.com/rss/2.0/headline',
        'https://www.investing.com/rss/news.rss',
    ],
    'politics_policy': [
        'https://feeds.reuters.com/Reuters/PoliticsNews',
        'https://feeds.reuters.com/reuters/topNews',
        'https://feeds.npr.org/1001/rss.xml',
    ],
    'economic_data': [
        'https://feeds.reuters.com/reuters/businessNews',
        'https://feeds.feedburner.com/usnews/Money',
        'https://www.bls.gov/feed/bls_latest.rss',  # Bureau of Labor Stats
    ]
}

# Keywords that map markets to relevant news categories
MARKET_KEYWORD_MAP = {
    # Fed / Interest rates
    'FED':        {'categories': ['fed_economy', 'markets'],
                   'keywords': ['federal reserve', 'fed', 'interest rate',
                                'fomc', 'powell', 'rate hike', 'rate cut',
                                'monetary policy', 'basis points']},
    'KXFED':      {'categories': ['fed_economy', 'markets'],
                   'keywords': ['federal reserve', 'fed', 'interest rate',
                                'fomc', 'powell', 'rate hike', 'rate cut']},

    # CPI / Inflation
    'CPI':        {'categories': ['economic_data', 'fed_economy'],
                   'keywords': ['inflation', 'cpi', 'consumer price',
                                'price index', 'core inflation', 'pce',
                                'deflation', 'prices rose', 'prices fell']},
    'KXCPI':      {'categories': ['economic_data', 'fed_economy'],
                   'keywords': ['inflation', 'cpi', 'consumer price',
                                'price index', 'core inflation']},

    # Unemployment / Jobs
    'UNEMPLOYMENT': {'categories': ['economic_data'],
                     'keywords': ['unemployment', 'jobs', 'nonfarm payroll',
                                  'jobless claims', 'labor market',
                                  'job growth', 'hiring', 'layoffs']},
    'KXUNEMP':    {'categories': ['economic_data'],
                   'keywords': ['unemployment', 'jobs', 'nonfarm payroll',
                                'jobless claims', 'labor market']},

    # GDP
    'GDP':        {'categories': ['economic_data', 'markets'],
                   'keywords': ['gdp', 'gross domestic product', 'economic growth',
                                'recession', 'contraction', 'expansion',
                                'q1', 'q2', 'q3', 'q4']},
    'KXGDP':      {'categories': ['economic_data', 'markets'],
                   'keywords': ['gdp', 'gross domestic product',
                                'economic growth', 'recession']},

    # S&P 500
    'INXD':       {'categories': ['markets'],
                   'keywords': ['s&p 500', 'spx', 'stock market', 'stocks',
                                'wall street', 'equity', 'dow jones',
                                'bull market', 'bear market', 'rally',
                                'selloff', 'market crash']},
    'INXW':       {'categories': ['markets'],
                   'keywords': ['s&p 500', 'spx', 'stock market', 'stocks',
                                'wall street', 'equity']},
    'INX':        {'categories': ['markets'],
                   'keywords': ['s&p 500', 'spx', 'stock market']},
    'KXINX':      {'categories': ['markets'],
                   'keywords': ['s&p 500', 'spx', 'stock market', 'equity']},

    # Nasdaq
    'NASDAQ':     {'categories': ['markets'],
                   'keywords': ['nasdaq', 'tech stocks', 'technology stocks',
                                'qqqq', 'composite', 'tech selloff']},
    'KXNDAQ':     {'categories': ['markets'],
                   'keywords': ['nasdaq', 'tech stocks', 'technology']},

    # Bitcoin
    'BTC':        {'categories': ['crypto'],
                   'keywords': ['bitcoin', 'btc', 'crypto', 'cryptocurrency',
                                'digital asset', 'coinbase', 'binance',
                                'crypto market', 'bitcoin price']},
    'BTCD':       {'categories': ['crypto'],
                   'keywords': ['bitcoin', 'btc', 'crypto', 'cryptocurrency']},
    'BTCW':       {'categories': ['crypto'],
                   'keywords': ['bitcoin', 'btc', 'crypto']},
    'KXBTC':      {'categories': ['crypto'],
                   'keywords': ['bitcoin', 'btc', 'crypto', 'cryptocurrency']},

    # Ethereum
    'ETH':        {'categories': ['crypto'],
                   'keywords': ['ethereum', 'eth', 'crypto',
                                'defi', 'smart contract']},
    'KXETH':      {'categories': ['crypto'],
                   'keywords': ['ethereum', 'eth', 'crypto']},

    # Oil / Gas / Gold
    'KXGAS':      {'categories': ['markets'],
                   'keywords': ['oil', 'gas', 'energy', 'opec', 'crude',
                                'natural gas', 'petroleum', 'gasoline']},
    'KXOIL':      {'categories': ['markets'],
                   'keywords': ['oil', 'crude', 'opec', 'petroleum',
                                'barrel', 'energy prices']},
    'KXGOLD':     {'categories': ['markets'],
                   'keywords': ['gold', 'precious metals', 'commodities',
                                'safe haven', 'gold price']},
}

# How long to cache news before re-fetching (seconds)
NEWS_CACHE_TTL = 300  # 5 minutes


class NewsSentiment:
    def __init__(self):
        self.logger    = logging.getLogger(__name__)
        self._cache    = {}       # {category: {'articles': [...], 'fetched_at': ts}}
        self._scores   = {}       # {ticker_prefix: {'score': float, 'ts': datetime}}

    def get_sentiment_for_market(self, ticker):
        """
        Given a market ticker, find the best matching keyword group,
        fetch relevant news, and return a sentiment score (-1 to +1)
        and a confidence score (0 to 1).
        Returns (score, confidence, summary) tuple.
        """
        prefix = self._get_ticker_prefix(ticker)
        if not prefix:
            return 0.0, 0.0, "No news mapping for this market"

        mapping = MARKET_KEYWORD_MAP[prefix]

        # Gather articles from all relevant categories
        articles = []
        for category in mapping['categories']:
            articles.extend(self._fetch_category(category))

        if not articles:
            return 0.0, 0.0, "No articles fetched"

        # Filter to articles relevant to this market
        keywords  = mapping['keywords']
        relevant  = self._filter_relevant(articles, keywords)

        if not relevant:
            return 0.0, 0.0, f"No articles matched keywords for {prefix}"

        # Score each article
        scores = []
        for article in relevant[:20]:  # Cap at 20 most recent
            score = self._score_article(article)
            scores.append(score)

        if not scores:
            return 0.0, 0.0, "No scoreable articles"

        avg_score  = sum(scores) / len(scores)
        confidence = min(len(scores) / 10.0, 1.0)  # More articles = more confidence

        # Build summary
        direction = "BULLISH" if avg_score > 0.05 else \
                    "BEARISH" if avg_score < -0.05 else "NEUTRAL"
        summary = (
            f"{direction} ({avg_score:+.3f}) from {len(scores)} articles "
            f"[confidence: {confidence:.0%}]"
        )

        self.logger.debug(
            f"Sentiment for {ticker}: {summary}"
        )

        return avg_score, confidence, summary

    def _get_ticker_prefix(self, ticker):
        """Find the longest matching prefix for a ticker."""
        best_match = None
        best_len   = 0
        for prefix in MARKET_KEYWORD_MAP:
            if ticker.upper().startswith(prefix.upper()):
                if len(prefix) > best_len:
                    best_match = prefix
                    best_len   = len(prefix)
        return best_match

    def _fetch_category(self, category):
        """
        Fetch all articles for a category.
        Uses cache to avoid hammering feeds every cycle.
        """
        now = time.time()
        if category in self._cache:
            cached = self._cache[category]
            if now - cached['fetched_at'] < NEWS_CACHE_TTL:
                return cached['articles']

        feeds   = NEWS_FEEDS.get(category, [])
        articles = []

        for feed_url in feeds:
            try:
                feed = feedparser.parse(feed_url)
                for entry in feed.entries[:10]:  # 10 most recent per feed
                    articles.append({
                        'title':   entry.get('title', ''),
                        'summary': entry.get('summary', ''),
                        'content': (entry.get('title', '') + ' ' +
                                    entry.get('summary', '')).lower(),
                        'published': entry.get('published', '')
                    })
            except Exception as e:
                self.logger.debug(
                    f"Failed to fetch feed {feed_url}: {e}"
                )

        self._cache[category] = {
            'articles':   articles,
            'fetched_at': now
        }

        return articles

    def _filter_relevant(self, articles, keywords):
        """Filter articles that contain at least one keyword."""
        relevant = []
        for article in articles:
            content = article['content'].lower()
            if any(kw.lower() in content for kw in keywords):
                relevant.append(article)
        return relevant

    def _score_article(self, article):
        """
        Score article sentiment using TextBlob.
        Returns polarity score from -1.0 to +1.0.
        Title is weighted more heavily than summary.
        """
        try:
            title_score   = TextBlob(article['title']).sentiment.polarity
            summary_score = TextBlob(article['summary']).sentiment.polarity
            # Title weighted 60%, summary 40%
            return (title_score * 0.6) + (summary_score * 0.4)
        except Exception:
            return 0.0

    def clear_cache(self):
        """Force clear the news cache."""
        self._cache = {}