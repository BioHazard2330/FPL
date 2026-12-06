import { Disclosure } from '@/components/ui/kit'

const USED: [string, string][] = [
  ['Team strength', 'Built from five seasons of goals and xG, then blended with the bookies’ odds. Updates after every game.'],
  ['Who takes the chances', 'Each player’s share of his team’s xG and xA this season, plus how often FPL credits assists in his position.'],
  ['Who plays', 'His record of 90s and cameos, predicted line-ups, injury and suspension flags, the matchday squad and the news.'],
  ['Predicted line-ups', 'Blended half and half with his own record of 60-minute games. Can’t override an injury doubt.'],
  ['Left out of the squad', 'A regular left out plays 60 minutes next time only about a quarter of the time, so his next game is marked down.'],
  ['Injury returns', 'FPL’s return date, else the press, else how long that kind of injury usually lasts. Each game counts on its own.'],
  ['Yellow-card bans', 'Players close to five or ten yellows are marked down for the game they’re likely to miss, before FPL flags it.'],
  ['Chips', 'Bench boost and triple captain are valued for every week left before they expire. The best week is the pick.'],
  ['Fixtures', 'Expected goals for both sides drive clean sheets, goals conceded, saves, bonus and defcon. Doubles add up, blanks count zero.'],
  ['Bonus', 'Last season’s bonus rate, adjusted for the fixture: forwards get more when their side should score, defenders when a clean sheet is likely.'],
  ['Defcon', 'Last season’s rate with this season counting extra, and a realistic spread game to game.'],
  ['Short records', 'Players with few games are pulled back towards average when we weigh a transfer. A hot start is often luck.'],
  ['Set pieces', 'Penalty, corner and free-kick duties from FPL, plus role changes we’ve seen in two or more games.'],
  ['Prices', 'Overnight rise chances from transfer trends, and FPL’s half-the-rise selling rule.'],
]

const TESTED: [string, string][] = [
  ['Planning further ahead', 'Looking 9 or 15 weeks ahead wasn’t clearly better than five, so the plan decides on five weeks and pencils in eight.'],
  ['Weighting recent form more', 'Made predictions worse every time.'],
  ['A three-game dip', 'Players usually bounce straight back. Only a total collapse tends to last.'],
  ['Scoring above or below xG', 'Doesn’t carry to the next game. Getting the chances does.'],
  ['A teammate missing', 'Others pick up a little, about 7%, only when a big chunk of the team’s chances is missing.'],
  ['Champions League in midweek', 'No real effect on league minutes.'],
  ['Re-sharing a team’s goals', 'Made predictions worse.'],
  ['Key attackers missing', 'The team still created what its form said it would.'],
  ['Short rest and rotation', 'Real but too small to change a decision.'],
  ['Club-specific home advantage', 'Doesn’t last season to season, so one league-wide figure is used.'],
  ['Clean-sheet odds', 'Checked against 2,268 games: 24.1% predicted, 23.1% happened.'],
  ['The 1.5-point transfer bar', 'Anything from 0 to 1.5 works about the same. Higher bars cost points, so it stays at 1.5.'],
  ['Exact minutes per appearance', 'Made goals and assists worse, so the round numbers stay.'],
  ['This season’s bonus', 'Made no real difference.'],
]

function List({ rows }: { rows: [string, string][] }) {
  return (
    <dl className="divide-y divide-divider">
      {rows.map(([k, v]) => (
        <div key={k} className="grid grid-cols-1 gap-1 py-2.5 md:grid-cols-[15rem_minmax(0,1fr)] md:gap-6">
          <dt className="text-[14px] font-semibold text-text">{k}</dt>
          <dd className="text-[14px] leading-snug text-text-muted">{v}</dd>
        </div>
      ))}
    </dl>
  )
}

/** WHAT THE MODEL KNOWS ABOUT FOOTBALL - the factors it reads, and the ones that were measured and left out. A factor is only
 * added when the stored history says it carries; the second list is the evidence for what was refused. */
export function Knowledge() {
  return (
    <Disclosure title="What goes into the numbers" summary="What we use, and what we tested and dropped">
      <div className="mb-2 text-[13px] font-medium text-text-faint">What we use</div>
      <List rows={USED} />
      <div className="mb-2 mt-6 text-[13px] font-medium text-text-faint">Tested and dropped</div>
      <List rows={TESTED} />
    </Disclosure>
  )
}
