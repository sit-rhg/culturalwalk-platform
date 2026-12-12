import { describe, expect, it } from 'vitest'

import UserProfilePage from '../index.vue'

describe('公开作者主页模块', () => {
  it('组件可正常导入', () => {
    expect(UserProfilePage).toBeTruthy()
  })
})
