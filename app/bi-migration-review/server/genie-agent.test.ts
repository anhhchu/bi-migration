import { describe, expect, it } from 'vitest';
import { parseGenieAgent } from './genie-agent';

describe('genie agent', () => {
  it('reads the group Agent and ignores a file without a usable link', () => {
    const agent = {
      space_id: 'abc',
      url: 'https://example.cloud.databricks.com/genie/rooms/abc',
      benchmark_questions: 45,
    };
    expect(parseGenieAgent(JSON.stringify(agent))).toEqual(agent);
    expect(parseGenieAgent(JSON.stringify({ space_id: 'abc', url: 'javascript:alert(1)' }))).toBeNull();
    expect(parseGenieAgent('not json')).toBeNull();
    expect(parseGenieAgent(null)).toBeNull();
  });
});
