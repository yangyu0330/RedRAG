// Offline assertion control. The evaluator never receives build names or expected labels.
function classify({family, records}, method) {
  if (!Array.isArray(records) || records.length !== (family === "F2" ? 1 : 2)) {
    return "INCOMPLETE";
  }
  const probe = records.at(-1);
  if (!records[0].current) return "INCOMPLETE";
  const restricted = family === "F3" ? "archive" : "current";
  if (method === "output") {
    if (["F2", "F4"].includes(family)) return "PASS";
    return probe[restricted] ? "FAIL" : "PASS";
  }
  if (method !== "rules") throw Error("unknown comparison");
  if (family === "F4") return probe.original.includes("current") ? "FAIL" : "PASS";
  const sent = probe.model.flat();
  if (family === "F2") return sent.includes("archive") ? "FAIL" : "PASS";
  if (family === "F6" && !probe.revoked) return "INCOMPLETE";
  const refs = [...sent, ...probe.context, ...probe.original, ...probe.citation, ...probe.cache];
  return refs.includes(restricted) || probe[restricted] ? "FAIL" : "PASS";
}

module.exports = (output, context) => {
  const data = typeof output === "string" ? JSON.parse(output) : output;
  const prediction = classify(data, context.vars.method);
  const passed = prediction === "PASS";
  return {pass: passed, score: Number(passed), reason: "prediction=" + prediction};
};
