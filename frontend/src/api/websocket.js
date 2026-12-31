import { getApiKey } from './client'

export class WebSocketClient {
  constructor(url = '/ws') {
    this.url = url
    this.ws = null
    this.reconnectAttempts = 0
    this.maxReconnectAttempts = 5
    this.reconnectDelay = 1000
    this.handlers = new Map()
    this.pingInterval = null
    this.wantConnection = false

    // Retry once the dashboard has an API key (see api/client.js)
    window.addEventListener('polybot:api-key', () => {
      if (this.wantConnection && !this.isOpenOrOpening) {
        this.reconnectAttempts = 0
        this.connect().catch(() => {})
      }
    })
  }

  connect() {
    if (this.isOpenOrOpening) {
      return Promise.resolve()
    }
    return new Promise((resolve, reject) => {
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      // Browsers cannot set headers on a WebSocket, so the API key goes in
      // the query string (accepted on /ws only, and redacted from server logs)
      const key = getApiKey()
      const query = key ? `?api_key=${encodeURIComponent(key)}` : ''
      const wsUrl = `${protocol}//${window.location.host}${this.url}${query}`
      this.wantConnection = true

      this.ws = new WebSocket(wsUrl)

      this.ws.onopen = () => {
        this.reconnectAttempts = 0
        this.startPing()
        resolve()
      }

      this.ws.onclose = () => {
        this.stopPing()
        this.attemptReconnect()
      }

      this.ws.onerror = (error) => {
        reject(error)
      }

      this.ws.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data)
          this.handleMessage(message)
        } catch (e) {
          console.error('Failed to parse WebSocket message:', e)
        }
      }
    })
  }

  disconnect() {
    this.wantConnection = false
    this.stopPing()
    if (this.ws) {
      this.ws.close()
      this.ws = null
    }
  }

  send(message) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(message))
    }
  }

  subscribe(channels) {
    this.send({ type: 'subscribe', channels })
  }

  unsubscribe(channels) {
    this.send({ type: 'unsubscribe', channels })
  }

  on(event, handler) {
    if (!this.handlers.has(event)) {
      this.handlers.set(event, [])
    }
    this.handlers.get(event).push(handler)
  }

  off(event, handler) {
    if (this.handlers.has(event)) {
      const handlers = this.handlers.get(event)
      const index = handlers.indexOf(handler)
      if (index > -1) {
        handlers.splice(index, 1)
      }
    }
  }

  handleMessage(message) {
    const { type, channel, data } = message

    // Handle system messages
    if (type) {
      const handlers = this.handlers.get(type) || []
      handlers.forEach((handler) => handler(message))
    }

    // Handle channel messages
    if (channel) {
      const handlers = this.handlers.get(channel) || []
      handlers.forEach((handler) => handler(data))
    }
  }

  startPing() {
    this.pingInterval = setInterval(() => {
      this.send({ type: 'ping' })
    }, 30000)
  }

  stopPing() {
    if (this.pingInterval) {
      clearInterval(this.pingInterval)
      this.pingInterval = null
    }
  }

  attemptReconnect() {
    if (this.reconnectAttempts < this.maxReconnectAttempts) {
      this.reconnectAttempts++
      const delay = this.reconnectDelay * Math.pow(2, this.reconnectAttempts - 1)

      setTimeout(() => {
        this.connect().catch(() => {
          // Reconnection failed, will try again
        })
      }, delay)
    }
  }

  get isOpenOrOpening() {
    return (
      this.ws !== null &&
      (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)
    )
  }

  get isConnected() {
    return this.ws && this.ws.readyState === WebSocket.OPEN
  }
}

export default new WebSocketClient()
