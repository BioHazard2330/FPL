import { lazy, Suspense, type CSSProperties } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { motion, useReducedMotion } from 'motion/react'
import { Toaster } from 'sonner'
import { LiveToasts } from '@/components/shell/LiveToasts'
import { AppSidebar } from '@/components/shell/AppSidebar'
import { ContextHeader } from '@/components/shell/ContextHeader'
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar'
import { CommandScreen } from '@/screens/Command/CommandScreen'
import { CommandPalette } from '@/components/shell/CommandPalette'
import { GoalFlash } from '@/components/shell/GoalFlash'
import { Wire } from '@/components/shell/Wire'
import { Atmosphere } from '@/components/shell/Atmosphere'
import { GoalTakeover } from '@/components/shell/GoalTakeover'
import { useLiveMeta } from '@/lib/useLiveMeta'
import { RouteStinger } from '@/components/shell/RouteStinger'
import { Skel, SkelMasthead } from '@/components/shell/ScreenStates'

// Every screen but Command is its own chunk: the three.js, leaflet and chart
// libraries only download when the screen that needs them is opened.
const MatchweekScreen = lazy(() => import('@/screens/Matchweek/MatchweekScreen').then((m) => ({ default: m.MatchweekScreen })))
const ClubScreen = lazy(() => import('@/screens/Profile/ClubScreen').then((m) => ({ default: m.ClubScreen })))
const MatchScreen = lazy(() => import('@/screens/Profile/MatchScreen').then((m) => ({ default: m.MatchScreen })))
const PlayerScreen = lazy(() => import('@/screens/Profile/PlayerScreen').then((m) => ({ default: m.PlayerScreen })))
const MyTeamScreen = lazy(() => import('@/screens/MyTeam/MyTeamScreen').then((m) => ({ default: m.MyTeamScreen })))
const PlanScreen = lazy(() => import('@/screens/Plan/PlanScreen').then((m) => ({ default: m.PlanScreen })))
const ReceiptsScreen = lazy(() => import('@/screens/Receipts/ReceiptsScreen').then((m) => ({ default: m.ReceiptsScreen })))
const AtlasScreen = lazy(() => import('@/screens/Atlas/AtlasScreen').then((m) => ({ default: m.AtlasScreen })))
const TableScreen = lazy(() => import('@/screens/Table/TableScreen').then((m) => ({ default: m.TableScreen })))
const FootballScreen = lazy(() => import('@/screens/Football/FootballScreen').then((m) => ({ default: m.FootballScreen })))
const AuditScreen = lazy(() => import('@/screens/Audit/AuditScreen').then((m) => ({ default: m.AuditScreen })))
const FieldScreen = lazy(() => import('@/screens/Field/FieldScreen').then((m) => ({ default: m.FieldScreen })))
const CompareScreen = lazy(() => import('@/screens/Compare/CompareScreen').then((m) => ({ default: m.CompareScreen })))
const ExplorerScreen = lazy(() => import('@/screens/Explorer/ExplorerScreen').then((m) => ({ default: m.ExplorerScreen })))
const PreviewsScreen = lazy(() => import('@/screens/Previews/PreviewsScreen').then((m) => ({ default: m.PreviewsScreen })))
const DeskScreen = lazy(() => import('@/screens/Desk/DeskScreen').then((m) => ({ default: m.DeskScreen })))
const ScoutScreen = lazy(() => import('@/screens/Scout/ScoutScreen').then((m) => ({ default: m.ScoutScreen })))
const AdvancedScreen = lazy(() => import('@/screens/Advanced/AdvancedScreen').then((m) => ({ default: m.AdvancedScreen })))
const EyeScreen = lazy(() => import('@/screens/Eye/EyeScreen').then((m) => ({ default: m.EyeScreen })))
const WarRoomScreen = lazy(() => import('@/screens/WarRoom/WarRoomScreen').then((m) => ({ default: m.WarRoomScreen })))
const VerdictsScreen = lazy(() => import('@/screens/Verdicts/VerdictsScreen').then((m) => ({ default: m.VerdictsScreen })))
const DugoutScreen = lazy(() => import('@/screens/Dugout/DugoutScreen').then((m) => ({ default: m.DugoutScreen })))
const SupercomputerScreen = lazy(() => import('@/screens/Supercomputer/SupercomputerScreen').then((m) => ({ default: m.SupercomputerScreen })))
const DecideScreen = lazy(() => import('@/screens/Decide/DecideScreen').then((m) => ({ default: m.DecideScreen })))
const AlbumScreen = lazy(() => import('@/screens/Album/AlbumScreen').then((m) => ({ default: m.AlbumScreen })))
const ProgrammeScreen = lazy(() => import('@/screens/Programme/ProgrammeScreen').then((m) => ({ default: m.ProgrammeScreen })))
const ProgrammeIntro = lazy(() => import('@/components/programme/ProgrammeIntro').then((m) => ({ default: m.ProgrammeIntro })))
const StoryScreen = lazy(() => import('@/screens/Story/StoryScreen').then((m) => ({ default: m.StoryScreen })))
const ArenaScreen = lazy(() => import('@/screens/Arena/ArenaScreen').then((m) => ({ default: m.ArenaScreen })))
const TvScreen = lazy(() => import('@/screens/Tv/TvScreen').then((m) => ({ default: m.TvScreen })))
const MapScreen = lazy(() => import('@/screens/Map/MapScreen').then((m) => ({ default: m.MapScreen })))
const VersusScreen = lazy(() => import('@/screens/Versus/VersusScreen').then((m) => ({ default: m.VersusScreen })))
const ReviewScreen = lazy(() => import('@/screens/Review/ReviewScreen').then((m) => ({ default: m.ReviewScreen })))
const LeaguesScreen = lazy(() => import('@/screens/Leagues/LeaguesScreen').then((m) => ({ default: m.LeaguesScreen })))
const LiveScreen = lazy(() => import('@/screens/Live/LiveScreen').then((m) => ({ default: m.LiveScreen })))

function RouteFallback() {
  return (
    <div className="animate-pulse pb-16">
      <SkelMasthead />
      <div className="space-y-3 px-10 py-8">
        <Skel className="h-40 w-full" />
        <Skel className="h-64 w-full" />
      </div>
    </div>
  )
}

// The page under the pointer catches the light: its sheen follows the cursor (CSS vars on that band only).
let lit: HTMLElement | null = null
function sheen(e: React.PointerEvent) {
  const band = (e.target as HTMLElement).closest?.('.screen-frame > * > *') as HTMLElement | null
  if (lit && lit !== band) {
    lit.style.removeProperty('--px')
    lit.style.removeProperty('--py')
  }
  lit = band
  if (!band) return
  const r = band.getBoundingClientRect()
  band.style.setProperty('--px', `${e.clientX - r.left}px`)
  band.style.setProperty('--py', `${e.clientY - r.top}px`)
}

function App() {
  const location = useLocation()
  const live = useLiveMeta()
  const reduceMotion = useReducedMotion()
  if (location.pathname === '/arena') {
    return <Suspense fallback={<div className="fixed inset-0 grid place-items-center bg-[#0a0d14] font-display text-2xl font-black uppercase text-paper/60">Switching on the floodlights</div>}><ArenaScreen /></Suspense>
  }
  if (location.pathname === '/tv') {
    return (
      <>
        <Suspense fallback={<div className="fixed inset-0 bg-[#07090d]" />}><TvScreen /></Suspense>
        <GoalTakeover />
      </>
    )
  }
  return (
    <SidebarProvider style={{ '--sidebar-width': '13rem' } as CSSProperties}>
      <AppSidebar />
      <SidebarInset className="min-w-0">
        <ContextHeader />
        <main onPointerMove={sheen} className={`flex-1 overflow-auto ${(live?.active_matches ?? []).length ? 'is-live' : ''}`}>
          <Atmosphere />
          <div className="screen-frame">
          <Suspense fallback={<RouteFallback />}>
          {/* each screen rises in as it opens (Motion); keyed by path so a new screen always enters */}
          <motion.div key={location.pathname} initial={reduceMotion ? false : { opacity: 0, y: 18, filter: 'blur(6px)' }}
            animate={{ opacity: 1, y: 0, filter: 'blur(0px)' }} transition={{ duration: 0.45, ease: [0.22, 1, 0.36, 1] }}>
          <Routes>
            <Route path="/" element={<CommandScreen />} />
            <Route path="/my-team" element={<MyTeamScreen />} />
            <Route path="/plan" element={<PlanScreen />} />
            <Route path="/receipts" element={<ReceiptsScreen />} />
            <Route path="/matchweek" element={<MatchweekScreen />} />
            <Route path="/club/:id" element={<ClubScreen />} />
            <Route path="/player/:id" element={<PlayerScreen />} />
            <Route path="/match/:id" element={<MatchScreen />} />
            <Route path="/football" element={<FootballScreen />} />
            <Route path="/atlas" element={<AtlasScreen />} />
            <Route path="/table" element={<TableScreen />} />
            <Route path="/desk" element={<DeskScreen />} />
            <Route path="/previews" element={<PreviewsScreen />} />
            <Route path="/compare" element={<CompareScreen />} />
            <Route path="/explorer" element={<ExplorerScreen />} />
            <Route path="/field" element={<FieldScreen />} />
            <Route path="/audit" element={<AuditScreen />} />
            <Route path="/scout" element={<ScoutScreen />} />
            <Route path="/advanced" element={<AdvancedScreen />} />
            <Route path="/live" element={<LiveScreen />} />
            <Route path="/review" element={<ReviewScreen />} />
            <Route path="/versus" element={<VersusScreen />} />
            <Route path="/map" element={<MapScreen />} />
            <Route path="/story" element={<StoryScreen />} />
            <Route path="/programme" element={<ProgrammeScreen />} />
            <Route path="/album" element={<AlbumScreen />} />
            <Route path="/war-room" element={<WarRoomScreen />} />
            <Route path="/decide" element={<DecideScreen />} />
            <Route path="/supercomputer" element={<SupercomputerScreen />} />
            <Route path="/dugout" element={<DugoutScreen />} />
            <Route path="/verdict" element={<VerdictsScreen />} />
            <Route path="/eye" element={<EyeScreen />} />
            <Route path="/leagues" element={<LeaguesScreen />} />
            <Route path="/market" element={<Navigate to="/scout" replace />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          </motion.div>
          </Suspense>
          </div>
        </main>
      </SidebarInset>
      <CommandPalette />
      <RouteStinger />
      <GoalFlash />
      <Wire />
      <GoalTakeover />
      {location.pathname === '/' && <Suspense fallback={null}><ProgrammeIntro /></Suspense>}
      <LiveToasts />
      <Toaster position="bottom-right" theme="dark" gap={10} visibleToasts={4} toastOptions={{ unstyled: true, classNames: {
        toast: 'flex w-[22rem] items-stretch overflow-hidden rounded-xl border border-white/10 bg-[#0d1218]/95 text-paper shadow-[0_24px_50px_-18px_rgba(0,0,0,0.95)] backdrop-blur-md',
        title: 'font-display text-[1.25rem] font-black uppercase leading-none',
        description: 'mt-1 text-[12.5px] text-paper/65',
      } }} />
    </SidebarProvider>
  )
}

export default App
