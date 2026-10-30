// A PEM passed by the frozen receiver pin, never a key in the receipt or env.
import { createPublicKey, verify } from "node:crypto";
let input = "";
for await (const chunk of process.stdin) input += chunk;
try {
  const { key, payload, signature, check_key } = JSON.parse(input);
  const issuer = createPublicKey(key);
  if (check_key) process.exit(issuer.asymmetricKeyType === "ed25519" ? 0 : 1);
  process.exit(issuer.asymmetricKeyType === "ed25519" &&
    verify(null, Buffer.from(payload, "utf8"), issuer, Buffer.from(signature, "base64")) ? 0 : 1);
} catch {
  process.exit(1);
}
