import AgentPanel from '../components/agent/AgentPanel.jsx'

export default function Agent() {
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-bold text-[#0B1024]">Xelobot Agent</h1>
        <p className="text-sm text-gray-600">
          Tell Xelobot what you want. It uses your connected accounts and business
          context to plan, write, design and prepare posts — and asks before
          carrying out sensitive actions.
        </p>
      </div>
      <AgentPanel module="general" title="Xelobot Agent" />
    </div>
  )
}
