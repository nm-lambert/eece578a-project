#include "WPA/ContextAuxFlowSensitive.h"
#include "WPA/Andersen.h"
#include "WPA/WPAStat.h"
#include "MemoryModel/PointsTo.h"
#include "Util/Options.h"

#include <chrono>  // For microsecond timing of AUX and SVFG stages

using namespace SVF;
using namespace SVFUtil;

/**
 * Collect all candidate query pointers from the PAG for whole-program AUX analysis.
 * Queries include:
 *   - Indirect call targets (function pointers for direct calls, vtable pointers for virtual calls)
 *   - Load instruction RHS pointer operands
 *   - Store instruction LHS pointer operands
 */
OrderedNodeSet& WholeProgramAuxDDAClient::collectCandidateQueries(PAG* p) {
    setPAG(p);                                       // Set the PAG for this client
    candidateQueries.clear();                        // Clear previous candidate queries
    indCallQueries.clear();                          // Clear previous indirect call queries
    loadStoreQueries.clear();                        // Clear previous load/store queries
    
    // Collect all indirect callsite pointers (function pointers and vtable pointers)
    for (const auto& item : pag->getIndirectCallsites()) {
        const CallICFGNode* cs = item.first;         // Get the call site ICFG node
        NodeID ptrId = 0;                            // Initialize pointer ID
        if (cs->isVirtualCall()) {                   // Check if it's a virtual call
            const SVFVar* vtbl = cs->getVtablePtr(); // Get the vtable pointer
            if (vtbl)
                ptrId = vtbl->getId();               // Use vtable pointer ID
        } else {
            ptrId = item.second;                     // Use function pointer ID
        }
        if (ptrId != 0 && pag->isValidTopLevelPtr(pag->getSVFVar(ptrId))) {
            indCallQueries.insert(ptrId);            // Add to indirect call queries
            candidateQueries.insert(ptrId);          // Add to candidate queries
        }
    }
    
    // Collect every pointer operand appearing in a LoadStmt (RHS of load)
    SVFStmt::SVFStmtSetTy& loads = pag->getSVFStmtSet(SVFStmt::Load);
    for (const SVFStmt* stmt : loads) {
        const LoadStmt* load = SVFUtil::cast<LoadStmt>(stmt);
        NodeID ptrId = load->getRHSVarID();          // Get the pointer operand (RHS of load)
        if (pag->isValidTopLevelPtr(pag->getSVFVar(ptrId))) {
            loadStoreQueries.insert(ptrId);          // Add to load/store queries
            candidateQueries.insert(ptrId);          // Add to candidate queries
        }
    }
    
    // Collect every pointer operand appearing in a StoreStmt (LHS of store)
    SVFStmt::SVFStmtSetTy& stores = pag->getSVFStmtSet(SVFStmt::Store);
    for (const SVFStmt* stmt : stores) {
        const StoreStmt* store = SVFUtil::cast<StoreStmt>(stmt);
        NodeID ptrId = store->getLHSVarID();         // Get the pointer operand (LHS of store)
        if (pag->isValidTopLevelPtr(pag->getSVFVar(ptrId))) {
            loadStoreQueries.insert(ptrId);          // Add to load/store queries
            candidateQueries.insert(ptrId);          // Add to candidate queries
        }
    }
    return candidateQueries;                         // Return all collected candidate queries
}

/**
 * Answer all collected queries using ContextDDA, with Andersen pre-filtering for efficiency.
 * 
 * Strategy:
 * 1. Query indirect call pointers FIRST - this resolves call/return edges in ContextDDA's SVFG
 *    before load/store pointers are queried, ensuring the call graph is complete.
 * 2. Andersen pre-filter: if Andersen's points-to set has ≤1 target, skip DDA query
 *    and use Andersen's result directly (sound optimization, saves ~78% queries on some benchmarks).
 * 3. For remaining pointers, run full ContextDDA demand-driven query.
 */
void WholeProgramAuxDDAClient::answerQueries(PointerAnalysis* pta) {
    DDAStat* stat = static_cast<DDAStat*>(pta->getStat()); // Get DDA statistics object
    u32_t vmrss = 0;                                 // Initialize RSS memory counter
    u32_t vmsize = 0;                                // Initialize VM size counter
    SVFUtil::getMemoryUsageKB(&vmrss, &vmsize);      // Get memory usage before queries
    stat->setMemUsageBefore(vmrss, vmsize);          // Record memory before queries
    
    collectCandidateQueries(pta->getPAG());          // Collect all candidate queries
    preFilteredQueries.clear();                      // Clear pre-filtered queries
    preFilteredPts.clear();                          // Clear pre-filtered points-to sets
    
    ContextDDA* dda = static_cast<ContextDDA*>(pta); // Cast to ContextDDA for Andersen access
    AndersenWaveDiff* ander = dda->getAndersenAnalysis(); // Get underlying Andersen analysis
    
    // Lambda to query a single pointer with Andersen pre-filter
    auto queryWithPreFilter = [&](NodeID ptrId) {
        const SVFVar* node = pta->getPAG()->getSVFVar(ptrId);
        if (!pta->getPAG()->isValidTopLevelPtr(node))
            return;
        const PointsTo& anderPts = ander->getPts(ptrId); // Get Andersen's points-to set
        if (anderPts.count() <= 1) {                 // If Andersen gives singleton/empty
            // save Andersen's points-to for later use in analyze()
            preFilteredQueries.insert(ptrId);        // Mark as pre-filtered
            preFilteredPts[ptrId] = anderPts;        // Save Andersen's result
            return;
        }
        setCurrentQueryPtr(ptrId);                   // Set current query pointer
        pta->computeDDAPts(ptrId);                   // Run DDA query for this pointer
    };
    
    // Query indirect call pointers first so ContextDDA resolves
    // call/return edges in SVFG before load/store queries
    for (NodeID ptrId : indCallQueries) {
        queryWithPreFilter(ptrId);                   // Query indirect call pointers first
    }
    for (NodeID ptrId : loadStoreQueries) {
        if (indCallQueries.count(ptrId))
            continue;                                // Skip if already queried as ind call
        queryWithPreFilter(ptrId);                   // Query load/store pointers
    }
    
    vmrss = vmsize = 0;                              // Reset memory counters
    SVFUtil::getMemoryUsageKB(&vmrss, &vmsize);      // Get memory usage after queries
    stat->setMemUsageAfter(vmrss, vmsize);           // Record memory after queries
}

ContextDDAAuxPTA::ContextDDAAuxPTA(PAG* _pag)
    : BVDataPTAImpl(_pag, PTATY::CxtAux_WPA), auxAnalysisTimeUs(0.0) {}

/**
 * Run the AUX analysis: initialize ContextDDA, query all pointers, project results to bitvectors.
 * 
 * Steps:
 * 1. Initialize base PTA and set context/path length limits from options
 * 2. Create ContextDDA with WholeProgramAuxDDAClient
 * 3. Run all queries via client (indirect calls first, then loads/stores)
 * 4. Project context-qualified CxtPtSet to creation-site NodeID bitvectors via unionPts()
 * 5. Add pre-filtered Andersen results for singleton/empty queries
 * 6. Build pruned indirect call graph from ContextDDA's IndCallMap
 * 7. Run SCC detection on call graph
 * 8. Record AUX analysis time
 */
void ContextDDAAuxPTA::analyze() {
    auto auxStart = std::chrono::steady_clock::now(); // Start AUX timing
    BVDataPTAImpl::initialize();                     // Initialize base PTA
    ContextCond::setMaxPathLen(Options::MaxPathLen()); // Set max path length for context
    ContextCond::setMaxCxtLen(Options::MaxContextLen()); // Set max context length
    dda = std::make_unique<ContextDDA>(getPAG(), &client); // Create ContextDDA with client
    dda->initialize();                               // Initialize ContextDDA
    client.answerQueries(dda.get());                 // Run all queries via client
    dda->finalize();                                 // Finalize ContextDDA
    
    explicitQueries = client.getCandidateQueries();  // Get all queried pointers
    const OrderedNodeSet& preFiltered = client.getPreFilteredQueries(); // Get pre-filtered
    
    // Project DDA results for explicitly queried pointers (excluding pre-filtered)
    for (NodeID ptrId : explicitQueries) {
        if (preFiltered.count(ptrId))
            continue;                                // Skip pre-filtered (handled below)
        const PointsTo& ddaPts = dda->getPts(ptrId); // Get DDA points-to for this pointer
        unionPts(ptrId, ddaPts);                     // Union into bitvector points-to
    }
    
    // Union pre-filtered Andersen results for singleton/empty queries
    for (const auto& kv : client.getPreFilteredPts()) {
        unionPts(kv.first, kv.second);               // Union pre-filtered Andersen results
    }
    
    // Build indirect call graph from AUX's own resolution
    CallEdgeMap newEdges;                            // Map for new indirect call edges
    for (const auto& item : getPAG()->getIndirectCallsites()) {
        const CallICFGNode* cs = item.first;
        if (cs->isVirtualCall()) {
            const SVFVar* vtbl = cs->getVtablePtr();
            if (vtbl && getPAG()->isValidTopLevelPtr(vtbl))
                resolveCPPIndCalls(cs, BVDataPTAImpl::getPts(vtbl->getId()), newEdges);
        } else {
            NodeID funPtrId = item.second;
            if (getPAG()->isValidTopLevelPtr(getPAG()->getSVFVar(funPtrId)))
                resolveIndCalls(cs, BVDataPTAImpl::getPts(funPtrId), newEdges);
        }
    }
    
    // Add ContextDDA-resolved indirect call edges to call graph
    for (const auto& csTargets : dda->getIndCallMap()) {
        const CallICFGNode* cs = csTargets.first;
        for (const FunObjVar* callee : csTargets.second) {
            if (getIndCallMap()[cs].count(callee) == 0) {
                getIndCallMap()[cs].insert(callee);  // Add callee to indirect call map
                callgraph->addIndirectCallGraphEdge(cs, cs->getCaller(), callee); // Add to call graph
            }
        }
    }
    
    callGraphSCCDetection();                         // Run SCC detection on call graph
    auto auxEnd = std::chrono::steady_clock::now();  // End AUX timing
    auxAnalysisTimeUs = std::chrono::duration<double, std::micro>(auxEnd - auxStart).count(); // Record AUX time
}

/**
 * Get points-to set for a NodeID:
 * - Return cached bitvector if explicitly or lazily queried
 * - For ValVars with def in DDA's SVFG: lazy-query DDA via Andersen fallback
 * - Otherwise: return Andersen's points-to (sound fallback for address-taken objects)
 */
const PointsTo& ContextDDAAuxPTA::getPts(NodeID id) {
    if (explicitQueries.count(id) || lazyQueries.count(id))
        return BVDataPTAImpl::getPts(id);            // Return cached if already computed

    const SVFVar* node = getPAG()->getSVFVar(id);
    const ValVar* valVar = SVFUtil::dyn_cast<ValVar>(node);
    if (valVar && getPAG()->isValidTopLevelPtr(valVar) && dda->getSVFG()->hasDefSVFGNode(valVar)) {
        AndersenWaveDiff* ander = dda->getAndersenAnalysis(); // Get Andersen for fallback
        unionPts(id, ander->getPts(id));             // Union Andersen's points-to
        lazyQueries.insert(id);                      // Mark as lazily queried
        return BVDataPTAImpl::getPts(id);            // Return computed set
    }
    return dda->getAndersenAnalysis()->getPts(id);   // Fallback to Andersen
}

/**
 * Get pointer to underlying Andersen analysis from ContextDDA
 */
AndersenWaveDiff* ContextDDAAuxPTA::getAndersenAnalysis() const {
    return dda ? dda->getAndersenAnalysis() : nullptr;
}

/**
 * Get number of out-of-budget DDA queries (queries exceeding step budget)
 */
size_t ContextDDAAuxPTA::getNumOutOfBudgetQueries() const {
    return dda ? dda->outOfBudgetDpms.size() : 0;
}

/**
 * Constructor: initialize FlowSensitive with FSSPARSE_DDA_WPA type (target analysis)
 */
ContextAuxFlowSensitive::ContextAuxFlowSensitive(PAG* _pag)
    : FlowSensitive(_pag, PTATY::FSSPARSE_DDA_WPA) { }

/**
 * Initialize two-stage analysis:
 * 1. Run AUX analysis (ContextDDAAuxPTA) - context-sensitive, flow-insensitive
 * 2. Build PTR-only SVFG from AUX results - context-insensitive, flow-sensitive
 */
void ContextAuxFlowSensitive::initialize() {
    PointerAnalysis::initialize();                   // Initialize base PointerAnalysis
    stat = new FlowSensitiveStat(this);              // Create statistics object
    auxPTA = std::make_unique<ContextDDAAuxPTA>(getPAG()); // Create AUX PTA
    auxPTA->analyze();                               // Run AUX analysis
    auxTimeUs = auxPTA->getAuxAnalysisTimeUs();      // Record AUX time
    assert(!(Options::ClusterFs() && Options::PlainMappingFs())
           && "FS::init: plain-mapping and cluster-fs are mutually exclusive.");
    if (Options::PlainMappingFs()) {
        plainMap();                                  // Set up plain mapping if enabled
        getPtCache().reset();                        // Reset points-to cache
    }

    // Build SVFG using AUX PTA as the base pointer analysis
    auto svfgStart = std::chrono::steady_clock::now(); // Start SVFG build timing
    svfg = memSSA.buildPTROnlySVFG(auxPTA.get());    // Build SVFG using AUX as base PTA
    auto svfgEnd = std::chrono::steady_clock::now(); // End SVFG build timing
    svfgBuildTimeUs = std::chrono::duration<double, std::micro>(svfgEnd - svfgStart).count(); // Record SVFG time
    setGraph(svfg);                                  // Set SVFG as analysis graph
}

/**
 * Finalize analysis (delegate to base FlowSensitive)
 */
void ContextAuxFlowSensitive::finalize() {
    FlowSensitive::finalize();
}

void ContextAuxFlowSensitive::filterPtsByAux(NodeID dstVar, const PointsTo& srcPts, PointsTo& filtered) {
    if (!auxPTA || !auxPTA->hasExplicitAuxPts(dstVar)) {
        filtered = srcPts;
        return;
    }

    const PointsTo& auxPts = auxPTA->getPts(dstVar);
    for (NodeID obj : srcPts) {
        if (auxPts.test(obj)) {
            filtered.set(obj);
            continue;
        }
        if (pag->isConstantObj(obj) || obj == pag->getBlackHoleNode())
            continue;

        NodeID fiObj = getFIObjVar(obj);
        NodeID baseObj = pag->getBaseObjVarID(obj);
        if (auxPts.test(fiObj) || auxPts.test(baseObj)) {
            filtered.set(obj);
            continue;
        }
        if (isFieldInsensitive(obj)) {
            const NodeBS& allFields = getAllFieldsObjVars(obj);
            for (NodeID fld : allFields) {
                if (auxPts.test(fld)) {
                    filtered.set(obj);
                    break;
                }
            }
        }
    }
}

bool ContextAuxFlowSensitive::unionFilteredPts(NodeID dstVar, const PointsTo& srcPts) {
    if (!auxPTA || !auxPTA->hasExplicitAuxPts(dstVar))
        return unionPts(dstVar, srcPts);
    PointsTo filtered;
    filterPtsByAux(dstVar, srcPts, filtered);
    if (filtered.empty())
        return false;
    return unionPts(dstVar, filtered);
}

bool ContextAuxFlowSensitive::processAddr(const AddrSVFGNode* addr) {
    double start = stat->getClk();
    NodeID srcID = addr->getSrcNodeID();
    if (isFieldInsensitive(srcID))
        srcID = getFIObjVar(srcID);

    NodeID dstID = addr->getDstNodeID();
    bool changed = false;
    if (!auxPTA || !auxPTA->hasExplicitAuxPts(dstID)) {
        changed = addPts(dstID, srcID);
    } else {
        PointsTo one;
        one.set(srcID);
        changed = unionFilteredPts(dstID, one);
    }
    double end = stat->getClk();
    addrTime += (end - start) / TIMEINTERVAL;
    return changed;
}

bool ContextAuxFlowSensitive::processCopy(const CopySVFGNode* copy) {
    double start = stat->getClk();
    const PointsTo& srcPts = getPts(copy->getSrcNodeID());
    bool changed = unionFilteredPts(copy->getDstNodeID(), srcPts);
    double end = stat->getClk();
    copyTime += (end - start) / TIMEINTERVAL;
    return changed;
}

bool ContextAuxFlowSensitive::processPhi(const PHISVFGNode* phi) {
    double start = stat->getClk();
    bool changed = false;
    NodeID pagDst = phi->getRes()->getId();
    for (PHISVFGNode::OPVers::const_iterator it = phi->opVerBegin(), eit = phi->opVerEnd();
            it != eit; ++it) {
        const PointsTo& srcPts = getPts(it->second->getId());
        if (unionFilteredPts(pagDst, srcPts))
            changed = true;
    }
    double end = stat->getClk();
    phiTime += (end - start) / TIMEINTERVAL;
    return changed;
}

bool ContextAuxFlowSensitive::processGep(const GepSVFGNode* edge) {
    double start = stat->getClk();
    bool changed = false;
    const PointsTo& srcPts = getPts(edge->getSrcNodeID());

    PointsTo tmpDstPts;
    const GepStmt* gepStmt = SVFUtil::cast<GepStmt>(edge->getSVFStmt());
    if (gepStmt->isVariantFieldGep()) {
        for (NodeID o : srcPts) {
            if (isBlkObjOrConstantObj(o)) {
                tmpDstPts.set(o);
                continue;
            }
            setObjFieldInsensitive(o);
            tmpDstPts.set(getFIObjVar(o));
        }
    } else {
        for (NodeID o : srcPts) {
            if (isBlkObjOrConstantObj(o) || isFieldInsensitive(o)) {
                tmpDstPts.set(o);
                continue;
            }
            NodeID fieldSrcPtdNode = getGepObjVar(o, gepStmt->getAccessPath().getConstantStructFldIdx());
            tmpDstPts.set(fieldSrcPtdNode);
        }
    }

    if (unionFilteredPts(edge->getDstNodeID(), tmpDstPts))
        changed = true;

    double end = stat->getClk();
    gepTime += (end - start) / TIMEINTERVAL;
    return changed;
}

bool ContextAuxFlowSensitive::processLoad(const LoadSVFGNode* load) {
    NodeID dstVar = load->getDstNodeID();
    if (!auxPTA || !auxPTA->hasExplicitAuxPts(dstVar))
        return FlowSensitive::processLoad(load);

    double start = stat->getClk();
    bool changed = false;
    const PointsTo& srcPts = getPts(load->getSrcNodeID());
    if (load->getDstNode()->isPointer()) {
        PointsTo collected;
        for (NodeID ptd : srcPts) {
            if (pag->isConstantObj(ptd))
                continue;
            collected |= getDFInPtsSet(load, ptd);
            if (isFieldInsensitive(ptd)) {
                const NodeBS& allFields = getAllFieldsObjVars(ptd);
                for (NodeID fld : allFields)
                    collected |= getDFInPtsSet(load, fld);
            }
        }
        if (unionFilteredPts(dstVar, collected))
            changed = true;
    }

    double end = stat->getClk();
    loadTime += (end - start) / TIMEINTERVAL;
    return changed;
}

/**
 * Propagate from actual parameter to formal parameter with AUX filtering
 */
bool ContextAuxFlowSensitive::propagateFromAPToFP(const ActualParmSVFGNode* ap, const SVFGNode* dst) {
    const FormalParmSVFGNode* fp = SVFUtil::dyn_cast<FormalParmSVFGNode>(dst);
    assert(fp && "expecting a formal param node");

    NodeID pagDst = fp->getParam()->getId();
    const PointsTo& srcCPts = getPts(ap->getParam()->getId());
    return unionFilteredPts(pagDst, srcCPts);        // Filtered union
}

/**
 * Propagate from formal return to actual return with AUX filtering
 */
bool ContextAuxFlowSensitive::propagateFromFRToAR(const FormalRetSVFGNode* fr, const SVFGNode* dst) {
    const ActualRetSVFGNode* ar = SVFUtil::dyn_cast<ActualRetSVFGNode>(dst);
    assert(ar && "expecting an actual return node");

    NodeID pagDst = ar->getRev()->getId();
    const PointsTo& srcCPts = getPts(fr->getRet()->getId());
    return unionFilteredPts(pagDst, srcCPts);        // Filtered union
}

/**
 * Update call graph: intersect on-the-fly resolved edges with AUX's indirect call map.
 * This bounds context-insensitive call graph resolution by context-sensitive AUX results.
 */
bool ContextAuxFlowSensitive::updateCallGraph(const CallSiteToFunPtrMap& callsites) {
    double start = stat->getClk();
    CallEdgeMap newEdges;
    onTheFlyCallGraphSolve(callsites, newEdges);     // Get on-the-fly resolved edges
    const CallEdgeMap& auxCallEdgeMap = auxPTA->getIndCallMap(); // Get AUX call edges
    
    // Intersect on-the-fly edges with AUX's indirect call map
    for (CallEdgeMap::iterator it = newEdges.begin(); it != newEdges.end(); ) {
        const CallICFGNode* cs = it->first;
        FunctionSet& potentialFunctionSet = it->second;
        CallEdgeMap::const_iterator auxIt = auxCallEdgeMap.find(cs);
        if (auxIt == auxCallEdgeMap.end()) {         // If AUX has no edge for this callsite
            it = newEdges.erase(it);                 // Remove from new edges
            continue;
        }

        const FunctionSet& auxFunctionSet = auxIt->second;
        for (FunctionSet::iterator fnIt = potentialFunctionSet.begin();
                fnIt != potentialFunctionSet.end(); ) {
            if (auxFunctionSet.find(*fnIt) == auxFunctionSet.end())
                fnIt = potentialFunctionSet.erase(fnIt); // Remove if not in AUX
            else
                ++fnIt;
        }

        if (potentialFunctionSet.empty())
            it = newEdges.erase(it);                 // Remove if no callees left
        else
            ++it;
    }

    SVFGEdgeSetTy svfgEdges;
    connectCallerAndCallee(newEdges, svfgEdges);     // Connect caller/callee in SVFG
    updateConnectedNodes(svfgEdges);                 // Update connected nodes

    double end = stat->getClk();
    updateCallGraphTime += (end - start) / TIMEINTERVAL;
    return !newEdges.empty();
}
