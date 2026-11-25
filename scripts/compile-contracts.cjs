const fs = require('node:fs');
const path = require('node:path');
const solc = require('solc');
const root = path.resolve(__dirname, '..');
const sources = Object.fromEntries(['ZPayEscrow.sol', 'TestToken.sol'].map(name => [name, { content: fs.readFileSync(path.join(root, 'contracts', name), 'utf8') }]));
const output = JSON.parse(solc.compile(JSON.stringify({ language: 'Solidity', sources, settings: {
  optimizer: { enabled: true, runs: 200 }, viaIR: true, evmVersion: 'paris',
  outputSelection: { '*': { '*': ['abi', 'evm.bytecode.object', 'evm.deployedBytecode.object', 'evm.methodIdentifiers'] } }
} })));
for (const err of output.errors || []) console.error(err.formattedMessage);
if ((output.errors || []).some(e => e.severity === 'error')) process.exit(1);
fs.mkdirSync(path.join(root, 'artifacts'), { recursive: true });
for (const [file, contracts] of Object.entries(output.contracts)) for (const [name, contract] of Object.entries(contracts)) {
  if (name === 'IERC20') continue;
  fs.writeFileSync(path.join(root, 'artifacts', `${name}.json`), JSON.stringify({
    contractName: name, source: file, compiler: solc.version(), abi: contract.abi,
    bytecode: '0x' + contract.evm.bytecode.object,
    deployedBytecode: '0x' + contract.evm.deployedBytecode.object,
    methods: contract.evm.methodIdentifiers
  }, null, 2) + '\n');
  console.log(`${name}: ${contract.evm.bytecode.object.length / 2} deployment bytes`);
}
