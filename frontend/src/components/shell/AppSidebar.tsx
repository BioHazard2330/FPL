import { NavLink, useLocation } from 'react-router-dom'
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from '@/components/ui/sidebar'
import { DESTINATIONS, NAV_SECTIONS } from '@/lib/nav'
import { useLive } from '@/lib/liveStore'

/** The rail (2026-12-02 floodlit rebuild): the wordmark, your gameweek as a live scoreboard card (points as they land,
 * live rank, how many of the eleven still to play), the destinations, and the stream's state at the foot. */
export function AppSidebar() {
  const { pathname } = useLocation()
  const { snapshot: live, connected } = useLive()
  const pts = live?.points
  const rank = live?.rank
  const kicked = pts && (pts.played > 0 || pts.live > 0)

  return (
    <Sidebar collapsible="icon" className="border-r border-white/10">
      <SidebarHeader className="border-b border-white/10 p-0">
        <div className="px-3 pb-3 pt-4 group-data-[collapsible=icon]:hidden">
          <div className="flex items-stretch">
            <span className="flex items-center bg-spot py-1 pl-2.5 pr-5 font-display text-[1.75rem] font-black leading-none text-ink [clip-path:polygon(0_0,100%_0,82%_100%,0_100%)]">FPL</span>
            <span className="ml-1 flex items-center font-display text-[1.75rem] font-black uppercase leading-none text-paper">Agent</span>
          </div>
          {live?.gw?.event && (
            <div className="mt-3 overflow-hidden rounded-md bg-gradient-to-br from-[#1d2a20] to-[#121613] ring-1 ring-white/10">
              <div className="flex items-baseline justify-between px-3 pt-2">
                <span className="text-[10px] font-bold uppercase tracking-[0.16em] text-paper/50">GW{live.gw.event} {kicked ? 'points' : 'projected'}</span>
                {pts && pts.live > 0 && <span className="pbp-live font-display text-[10px] font-black uppercase text-[#ff6b55]">● {pts.live} live</span>}
              </div>
              <div className="flex items-end justify-between px-3 pb-2">
                <span className="tabular font-display text-[2.6rem] font-black leading-none text-paper">
                  {kicked ? pts!.points : Math.round((live.squad ?? []).filter((s) => s.slot === 'starting').reduce((t, s) => t + (s.xp ?? 0) * (s.is_captain ? 2 : 1), 0))}
                </span>
                {rank?.estimated_rank != null && (
                  <span className="text-right">
                    <span className="block text-[10px] font-bold uppercase tracking-[0.12em] text-paper/45">rank</span>
                    <span className="tabular font-display text-lg font-black leading-none text-paper">{(rank.estimated_rank / 1000).toFixed(0)}k</span>
                    {rank.rank_gain != null && rank.rank_gain !== 0 && (
                      <span className={`ml-1 text-[11px] font-black ${rank.rank_gain > 0 ? 'text-[#3ddc84]' : 'text-[#ff6b55]'}`}>{rank.rank_gain > 0 ? '▲' : '▼'}</span>
                    )}
                  </span>
                )}
              </div>
              {pts && (
                <div className="flex h-1.5">
                  <div className="bg-paper/80" style={{ flex: pts.played }} />
                  <div className="bg-alert-red" style={{ flex: pts.live }} />
                  <div className="bg-white/10" style={{ flex: pts.yet_to_play }} />
                </div>
              )}
            </div>
          )}
        </div>
      </SidebarHeader>
      <SidebarContent className="py-1">
        {NAV_SECTIONS.map((section) => (
          <SidebarGroup key={section.label} className="px-0 py-1">
            <SidebarGroupLabel className="px-4 text-[10px] font-bold uppercase tracking-[0.2em] text-paper/35">
              {section.label}
            </SidebarGroupLabel>
            <SidebarGroupContent>
              <SidebarMenu className="gap-px px-2">
                {section.routes.map((route) => {
                  const d = DESTINATIONS.find((x) => x.to === route)
                  if (!d) return null
                  const isActive = 'end' in d && d.end ? pathname === d.to : pathname.startsWith(d.to)
                  return (
                    <SidebarMenuItem key={d.to}>
                      <SidebarMenuButton
                        tooltip={d.label}
                        className={
                          isActive
                            ? 'relative rounded-md bg-gradient-to-r from-spot/25 to-transparent font-semibold text-paper hover:bg-spot/25 hover:text-paper before:absolute before:inset-y-1 before:left-0 before:w-[3px] before:rounded-full before:bg-spot before:shadow-[0_0_12px_var(--spot)]'
                            : 'rounded-md text-paper/60 hover:bg-white/[0.06] hover:text-paper'
                        }
                        render={
                          <NavLink to={d.to} end={'end' in d ? d.end : false} viewTransition>
                            <d.icon strokeWidth={2.2} className={`size-4 ${isActive ? 'text-spot' : ''}`} />
                            <span className="font-display text-[16px] font-bold uppercase tracking-[0.03em]">{d.label}</span>
                          </NavLink>
                        }
                      />
                    </SidebarMenuItem>
                  )
                })}
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        ))}
      </SidebarContent>
      <SidebarFooter className="border-t border-white/10 group-data-[collapsible=icon]:hidden">
        <div className="flex items-center gap-2 px-2 text-[11px] text-paper/45">
          <span className={`size-1.5 rounded-full ${connected ? 'bg-[#3ddc84]' : 'bg-broadcast-gold'}`} />
          {connected ? 'Connected to the live stream' : 'Stream down, polling'}
        </div>
      </SidebarFooter>
    </Sidebar>
  )
}
