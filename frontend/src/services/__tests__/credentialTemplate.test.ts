import { describe, expect, it } from 'vitest';

import {
  credentialFieldsOf,
  type CredentialTemplate,
} from '../integrationService';

describe('credentialFieldsOf', () => {
  it('从后台保存结构 { fields: [...] } 中取出真实字段，不把 fields 当字段名', () => {
    const template: CredentialTemplate = {
      fields: [
        { key: 'username', label: '用户名', type: 'text', required: true, placeholder: '请输入用户名' },
        { key: 'password', label: '密码', type: 'password', required: true, help_url: 'https://example.com/token' },
      ],
    };

    const fields = credentialFieldsOf(template);

    expect(fields).toHaveLength(2);
    expect(fields.map((f) => f.key)).toEqual(['username', 'password']);
    expect(fields.map((f) => f.label)).toEqual(['用户名', '密码']);
    expect(fields[1].type).toBe('password');
    // 关键回归：旧实现 Object.entries(template) 会拿到 key "fields"，
    // 渲染成一个名为 fields 的输入框；新实现只返回字段数组。
    expect(fields.some((f) => f.key === 'fields')).toBe(false);
  });

  it('空模板 / null / 脏数据返回空数组，且不会抛错', () => {
    expect(credentialFieldsOf(null)).toEqual([]);
    expect(credentialFieldsOf(undefined)).toEqual([]);
    expect(credentialFieldsOf({} as CredentialTemplate)).toEqual([]);
    expect(credentialFieldsOf({ fields: null } as unknown as CredentialTemplate)).toEqual([]);
  });
});
