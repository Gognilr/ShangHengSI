// 只验证隔离容器内官方信令。两个临时设备不发送媒体、不建立远控通道。
import { generateKeyPairSync, sign } from 'node:crypto'
import { setTimeout as delay } from 'node:timers/promises'
import { spawn } from 'node:child_process'
import { networkInterfaces } from 'node:os'
import { connect as connectTls } from 'node:tls'
import { once } from 'node:events'

function check(value, step) {
  if (!value) throw new Error(step)
}
check(Object.values(networkInterfaces()).flat().every(a => a.internal), '必须断网运行')
const server = spawn('/test/server', [], { stdio: 'ignore' })
const clients = []
let stage = '启动'
const limit = setTimeout(() => {
  console.error('信令联调超时', stage)
  process.exit(1)
}, 30000)

async function connect() {
  stage = 'WSS'
  const ws = new WebSocket('wss://127.0.0.1:9090/ws/signal')
  clients.push(ws)
  const queue = []
  let notify
  ws.onmessage = ({ data }) => {
    queue.push(JSON.parse(data))
    notify?.()
  }
  await new Promise((resolve, reject) => {
    ws.onopen = resolve
    ws.onerror = event => reject(new Error('WSS ' + (event.error?.cause?.code || '握手失败')))
  })
  ws.onclose = () => notify?.()
  return {
    send: body => ws.send(JSON.stringify(body)),
    async read(type) {
      stage = type
      for (;;) {
        check(ws.readyState === WebSocket.OPEN, '连接提前关闭 ' + type)
        if (!queue.length) await new Promise(resolve => { notify = resolve })
        check(queue.length, '未收到 ' + type)
        const msg = queue.shift()
        if (msg.type === type) return msg
        check(!['login', 'device_invite', 'user_join_transmission'].includes(msg.type), '信令回执顺序')
      }
    }
  }
}

// 与原版 DeviceLogin 一致。首次注册只使用内存中的临时设备密钥。
async function login(peer, keys, user_id = '') {
  const public_key = keys.publicKey.export({ format: 'jwk' }).x
  const proof = { version: 1, public_key: Buffer.from(public_key, 'base64url').toString('hex') }
  const request = { type: 'login', user_id, device_key: proof }
  peer.send(request)
  const challenge = await peer.read('login_challenge')
  check(challenge.user_id === user_id && challenge.device_key_version === 1 &&
        challenge.password_required === false, '设备挑战')
  proof.nonce = challenge.nonce
  const text = JSON.stringify(['crossdesk.device-login.v1', user_id, proof.public_key, proof.nonce])
  proof.signature = sign(null, Buffer.from(text), keys.privateKey).toString('hex')
  peer.send(request)
  const result = await peer.read('login')
  check(result.status === 'success' && result.device_key_version === 1, '设备注册或登录')
  return result.user_id.split('@')[0]
}

try {
  // 等待同一端口经正常证书验证后再建 WSS。只重试尚未监听的情况。
  for (;;) {
    check(server.exitCode === null, '启动信令')
    const socket = connectTls({ host: '127.0.0.1', port: 9090 })
    try {
      await once(socket, 'secureConnect')
      break
    } catch (err) {
      if (err.code !== 'ECONNREFUSED') throw new Error('TLS ' + err.code)
      await delay(150)
    } finally {
      socket.destroy()
    }
  }
  const host = await connect()
  const hostId = await login(host, generateKeyPairSync('ed25519'))
  const keys = generateKeyPairSync('ed25519')
  const admin = await login(await connect(), keys)
  const viewer = await connect()
  const viewerId = await login(viewer, keys, 'C-' + admin)
  check(hostId && admin && hostId !== admin && viewerId === 'C-' + admin, '两台独立设备')

  let sequence = 0
  async function invite(action, args = {}) {
    const request_id = String(++sequence)
    host.send({ type: 'device_invite', action, request_id, ...args })
    const ack = await host.read('device_invite')
    check(ack.request_id === request_id && ack.action === action &&
          ack.user_id === hostId && ack.status === 'success', '邀请回执 ' + action)
    return ack
  }
  const pending = await invite('issue', { mode: 'once' })
  check(pending.invite_id && pending.remaining_uses === 1, '单次签发')
  const revoked = await invite('revoke', { invite_id: pending.invite_id })
  check(!revoked.invite_id && !(await invite('status')).invite_id, '撤销后无有效邀请')
  console.log('本机 WSS 单次签发、撤销及状态复查通过')

  const current = await invite('issue', { mode: 'once' })
  check(current.invite_id && current.invite_id !== pending.invite_id &&
        current.code && current.remaining_uses === 1, '第二次签发')
  viewer.send({ type: 'join_transmission', user_id: viewerId,
                transmission_id: hostId + '@invite:' + current.code, request_id: '1' })
  const used = await host.read('device_invite')
  const joined = await host.read('user_join_transmission')
  check(used.action === 'used' && used.invite_id === current.invite_id &&
        used.remaining_uses === 0 && used.user_id === hostId, '一次消费')
  check(joined.status === 'success' && joined.user_id === viewerId &&
        joined.transmission_id === hostId && !(await invite('status')).invite_id, '信令关联')
  console.log('本机 WSS 新邀、一次消费、双端标识和剩余次数通过。未验证商衡授权、视频和输入。')
} finally {
  clearTimeout(limit)
  for (const ws of clients) ws.close()
  server.kill()
}
