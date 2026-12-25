// 仓库未安装 @types/node；E2E 仅依赖这两个 Node 全局，避免新增依赖。
type Buffer = Uint8Array

declare const Buffer: {
  from(input: string, encoding?: string): Buffer
  alloc(size: number): Buffer
}

declare const process: {
  env: Record<string, string | undefined>
}
