import type { FullConfig } from '@nekosu/maa-tools'

const config: FullConfig = {
  cwd: import.meta.dirname,
  maaVersion: 'latest',
  interfacePath: 'assets/interface.json',
  check: {
    override: {
      // MPE 编辑器写入的 $__mpe_config_* 会报 warning；不忽略会导致 CI exit 1
      'mpe-config': 'ignore',
      // next 与 on_error 共用同一收尾/停止节点时触发 duplicate-next；保留现有路由结构
      'duplicate-next': 'ignore'
    }
  }
}

export default config
