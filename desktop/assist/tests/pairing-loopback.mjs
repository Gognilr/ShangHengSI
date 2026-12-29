// Windows 仅负责匿名管道，WSS 和信令数据库都在无外部网络的容器中。不得把管道内容写入日志。
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { networkInterfaces } from 'node:os'
import { resolve } from 'node:path'
import { createInterface } from 'node:readline'
import { setTimeout as delay } from 'node:timers/promises'
import { connect as tls } from 'node:tls'

const builder = 'sha256:d077a88897d1d880948465b4a1ec0ca0f0d786c9888fe1db21721990e3f019f3'
const isolated = ['run', '--rm', '--network', 'none', '--pull=never', '--read-only', '--cap-drop=ALL',
  '--user', '10003:10003', '--tmpfs', '/tmp:uid=10003,gid=10003,mode=0700']

async function runWindows() {
  const [, , testExe, server] = process.argv
  if (!testExe || !server) throw new Error('缺少测试程序或信令')
  const cert = spawnSync('docker', [...isolated, builder, 'sh', '-ec', `
    cd /tmp
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 \\
      -subj /CN=localhost -addext subjectAltName=IP:127.0.0.1 \\
      -keyout api.crossdesk.cn.key -out api.crossdesk.cn_bundle.crt
    tar cf - api.crossdesk.cn.key api.crossdesk.cn_bundle.crt
  `], { windowsHide: true })
  if (cert.status) throw new Error('临时证书创建失败')
  const pipe = spawn('docker', [...isolated, '-i',
    '--tmpfs', '/var/lib/crossdesk:uid=10003,gid=10003,mode=0700',
    '--tmpfs', '/var/log/crossdesk:uid=10003,gid=10003,mode=0700',
    '-v', resolve(server) + ':/test/server:ro',
    '-v', import.meta.filename + ':/test/test.mjs:ro', 'node:24.14.1-slim', 'sh', '-ec', `
      cd /var/lib/crossdesk
      mkdir certs db
      tar xf - -C certs
      export NODE_EXTRA_CA_CERTS=/var/lib/crossdesk/certs/api.crossdesk.cn_bundle.crt
      export CROSSDESK_ICE_SERVERS='[]'
      exec node /test/test.mjs --isolated
    `], { windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'] })
  const closed = once(pipe, 'close')
  pipe.stdin.write(cert.stdout)
  cert.stdout.fill(0)
  // 必须等 tar 读完，不能提前混写首个请求。
  const [ready] = await Promise.race([once(pipe.stdout, 'data'), closed])
  if (String(ready).trim() !== 'ready') throw new Error('隔离容器启动失败')
  const fixture = spawn(resolve(testExe), [], { windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'] })
  const finished = once(fixture, 'close')
  pipe.stdout.pipe(fixture.stdin)
  fixture.stdout.pipe(pipe.stdin)
  const [[code], [serverCode]] = await Promise.all([finished, closed])
  if (code !== 0 || serverCode !== 0) throw new Error('受管身份与回执校验未通过')
  console.log('受管 C++ 双身份、官方 WSS 签发、撤销查空、重新签发、消费代次与对端标识通过。未运行媒体或输入。')
}

async function runIsolated() {
  if (!Object.values(networkInterfaces()).flat().every(a => a.internal)) process.exit(2)
  const timer = setTimeout(() => process.exit(3), 30000)
  const server = spawn('/test/server', [], { stdio: 'ignore' })
  const sockets = []
  const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]()
  async function connect() {
    const socket = new WebSocket('wss://127.0.0.1:9090/ws/signal')
    sockets.push(socket)
    const queue = []
    let wake
    socket.onmessage = ({ data }) => {
      queue.push(data)
      wake?.()
    }
    await new Promise((ok, fail) => { socket.onopen = ok; socket.onerror = fail })
    async function receive() {
      if (!queue.length) await new Promise(resolve => { wake = resolve })
      process.stdout.write(queue.shift() + '\n')
    }
    async function send() {
      const { done, value } = await input.next()
      if (done) throw new Error()
      socket.send(value)
    }
    async function exchange() {
      await send()
      await receive()
    }
    await exchange()
    await exchange()
    return { send, receive, exchange, socket }
  }
  try {
    for (;;) {
      const probe = tls({ host: '127.0.0.1', port: 9090 })
      try {
        await once(probe, 'secureConnect')
        break
      } catch (error) {
        if (error.code !== 'ECONNREFUSED') throw error
        await delay(150)
      } finally { probe.destroy() }
    }
    process.stdout.write('ready\n')
    const host = await connect()
    const registration = await connect()
    registration.socket.close()
    await new Promise(resolve => { registration.socket.onclose = resolve })
    const viewer = await connect()
    for (let step = 0; step < 4; step++) await host.exchange()
    await viewer.send()
    await host.receive()
    await host.receive()
    await host.exchange()
  } finally {
    for (const socket of sockets) socket.close()
    server.kill()
    clearTimeout(timer)
  }
}

try {
  if (process.platform === 'win32') await runWindows()
  else if (process.argv[2] === '--isolated') await runIsolated()
  else process.exit(2)
} catch {
  console.error('设备身份与邀请回环验证失败')
  process.exit(1)
}
