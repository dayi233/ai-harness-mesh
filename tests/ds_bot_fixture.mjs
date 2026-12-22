import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { name, inject } from "BOT_ENTRY";
import { apply as runTeam } from "BOT_HOST";
export { name, inject };
export async function apply(ctx, config) {
  const team = runTeam(ctx, config);
  const home = process.env.DSH_HOME;
  setTimeout(async () => {
    try {
      await team.bootstrap();
      const view = await team.apiEndpoint('api-set', {enabled:true,host:'127.0.0.1',port:0});
      const result = await team.apiEndpoint('api-token-create', {
        name:'temporary mesh test', targetScope:'all_public', scopes:['read','message'],
        expiresAt:Date.now()+300000
      });
      writeFileSync(join(home, 'fixture.tmp'), JSON.stringify([view.baseUrl,result.token]), {mode:0o600,flag:'wx'});
    } catch (e) {
      console.error("test setup failed", e.name);
    }
  },1200);
}
