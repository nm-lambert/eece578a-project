// driver for pointer analysis experiments
//
// Evaluates four pointer analysis 'modes':
//   - ander:       Andersen inclusion-based (flow-/context-insensitive)
//   - cxt:         ContextDDA queried on all load, store, indirect calls (standalone AUX)
//   - fspta-ander: Baseline staged sparse flow-sensitive analysis (Andersen AUX + SFSA)
//   - fspta-dda:   New staged sparse flow-sensitive analysis (ContextDDA AUX + SFSA)
//
// Outputs structured CSV metrics to file or stdout, and optionally exports
// static points-to sets keyed by !exp_site metadata for runtime verification

#include "SVF-LLVM/LLVMModule.h"
#include "SVF-LLVM/LLVMUtil.h"
#include "SVF-LLVM/PAGBuilder.h"
#include "WPA/Andersen.h"
#include "WPA/ContextAuxFlowSensitive.h"
#include "WPA/FlowSensitive.h"
#include "Util/CommandLine.h"
#include "Util/Options.h"

#include <llvm/IR/Constants.h>
#include <llvm/IR/GlobalObject.h>
#include <llvm/IR/Instruction.h>
#include <llvm/IR/Metadata.h>

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <unistd.h>
#include <unordered_map>
#include <vector>

using namespace SVF;

// Command-line options for experiment configuration
static Option<std::string> ExpMode(
    "exp-mode",
    "Analysis mode: ander, cxt, fspta-ander, fspta-dda",
    "ander"
);

static Option<std::string> ExpCsvOut(
    "exp-csv",
    "Output CSV file path (prints to stdout if empty)",
    ""
);

static Option<std::string> ExpStaticPtsOut(
    "exp-static-pts",
    "Optional output file for static points-to sets keyed by !exp_site metadata",
    ""
);

// Get peak RSS memory usage in MB from /proc/self/status or getrusage fallback
static double getPeakRssMB() {
    std::ifstream status("/proc/self/status");
    std::string line;
    while (std::getline(status, line)) {
        if (line.rfind("VmHWM:", 0) == 0) {
            std::istringstream iss(line.substr(6));
            double kb = 0.0;
            if (iss >> kb)
                return kb / 1024.0;
        }
    }
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0)
        return static_cast<double>(ru.ru_maxrss) / 1024.0;
    return 0.0;
}

// Extract !exp_site metadata ID from an LLVM Value (Instruction or GlobalObject)
// Returns 0 if no metadata or invalid format
static uint32_t getExpSiteId(const llvm::Value* val) {
    if (!val)
        return 0;
    const llvm::MDNode* md = nullptr;
    if (const auto* inst = llvm::dyn_cast<llvm::Instruction>(val))
        md = inst->getMetadata("exp_site");
    else if (const auto* gobj = llvm::dyn_cast<llvm::GlobalObject>(val))
        md = gobj->getMetadata("exp_site");
    if (!md || md->getNumOperands() < 1)
        return 0;
    if (const auto* cmd = llvm::dyn_cast<llvm::ConstantAsMetadata>(md->getOperand(0))) {
        if (const auto* ci = llvm::dyn_cast<llvm::ConstantInt>(cmd->getValue()))
            return static_cast<uint32_t>(ci->getZExtValue());
    }
    return 0;
}

// Determine if a store qualifies for static strong update
static bool isStrongUpdateStoreStatic(PointerAnalysis* pta, PAG* pag, NodeID ptrId) {
	const PointsTo& pts = pta->getPts(ptrId);
    if (pts.count() != 1) return false;
    NodeID singleton = *pts.begin();
    if (pta->isHeapMemObj(singleton) || pta->isArrayMemObj(singleton)) return false;
    const BaseObjVar* base = pag->getBaseObject(singleton);
    if (!base || base->isFieldInsensitive()) return false;
    if (pta->isLocalVarInRecursiveFun(singleton)) return false;
    return true;
}

// Export static points-to sets for all load/store pointers, keyed by !exp_site metadata
// Format: DEREF <deref_site> <has_wildcard> <alloc_site1> <alloc_site2> etc
static void dumpStaticPtsForVerification(const std::string& path, PointerAnalysis* pta, PAG* pag) {
    std::ofstream out(path);
    if (!out.is_open()) {
        std::cerr << "Error: cannot open static pts output file: " << path << "\n";
        return;
    }
    LLVMModuleSet* lms = LLVMModuleSet::getLLVMModuleSet();
    std::unordered_map<NodeID, uint32_t> objToSiteId;
    std::unordered_map<NodeID, bool> objIsWildcard;
    for (PAG::iterator it = pag->begin(), eit = pag->end(); it != eit; ++it) {
        NodeID nid = it->first;
        if (!SVFUtil::isa<ObjVar>(it->second)) continue;
        const BaseObjVar* base = pag->getBaseObject(nid);
        if (!base) {
            objIsWildcard[nid] = true;
            continue;
        }
        if (SVFUtil::isa<DummyObjVar>(base)) {
            objIsWildcard[nid] = true;
            continue;
        }
        uint32_t siteId = 0;
        if (lms->hasLLVMValue(base)) {
            const llvm::Value* lv = lms->getLLVMValue(base);
            siteId = getExpSiteId(lv);
        }
        if (siteId == 0 && base->getICFGNode() && lms->hasLLVMValue(base->getICFGNode())) {
            const llvm::Value* lv = lms->getLLVMValue(base->getICFGNode());
            siteId = getExpSiteId(lv);
        }
        if (siteId > 0) objToSiteId[nid] = siteId;
        else objIsWildcard[nid] = true;
    }

    // Lambda to emit one load/store dereference site with its static points-to targets
    auto emitDerefStmt = [&](const SVFStmt* stmt, NodeID ptrId) {
        const ICFGNode* icfgNode = stmt->getICFGNode();
        if (!icfgNode || !lms->hasLLVMValue(icfgNode)) return;
        const llvm::Value* instVal = lms->getLLVMValue(icfgNode);
        uint32_t derefSite = getExpSiteId(instVal);
        if (derefSite == 0) return;
        const PointsTo& pts = pta->getPts(ptrId);
        bool hasWildcard = false;
        std::set<uint32_t> targetSites;
        for (NodeID objId : pts) {
            auto itSite = objToSiteId.find(objId);
            if (itSite != objToSiteId.end()) targetSites.insert(itSite->second);
            else if (objIsWildcard[objId]) hasWildcard = true;
        }
        out << "DEREF " << derefSite << " " << (hasWildcard ? 1 : 0);
        for (uint32_t s : targetSites) out << " " << s;
        out << "\n";
    };

    // Emit all load and store dereference sites
    for (const SVFStmt* stmt : pag->getSVFStmtSet(SVFStmt::Load)) {
        const LoadStmt* load = SVFUtil::cast<LoadStmt>(stmt);
        emitDerefStmt(stmt, load->getRHSVarID());
    }
    for (const SVFStmt* stmt : pag->getSVFStmtSet(SVFStmt::Store)) {
        const StoreStmt* store = SVFUtil::cast<StoreStmt>(stmt);
        emitDerefStmt(stmt, store->getLHSVarID());
    }
}

int main(int argc, char** argv) {
    // Parse command line options and get input bitcode file(s)
    auto moduleNameVec = OptionBase::parseOptions(
        argc, argv, "SVF Experiment Evaluator", "[options] <input-bitcode...>"
    );

    // Build PAG (Program Assignment Graph) from LLVM module
    auto pagStart = std::chrono::steady_clock::now();
    LLVMModuleSet::buildSVFModule(moduleNameVec);
    PAGBuilder builder;
    PAG* pag = builder.build();
    auto pagEnd = std::chrono::steady_clock::now();
    double pagBuildTimeUs = std::chrono::duration<double, std::micro>(pagEnd - pagStart).count();
    std::string mode = ExpMode();

    // Pointers to analysis objects for each mode
    AndersenWaveDiff* anderPtr = nullptr;
    std::unique_ptr<ContextDDAAuxPTA> cxtAuxPtr;
    std::unique_ptr<FlowSensitive> fsPtr;
    std::unique_ptr<ContextAuxFlowSensitive> fsDdaPtr;

    PointerAnalysis* primaryPTA = nullptr;
    PointerAnalysis* aliasQueryPTA = nullptr;

    double auxTimeUs = 0.0;
    double svfgBuildTimeUs = 0.0;
    double solveTimeUs = 0.0;
    double totalTimeUs = 0.0;
    size_t oobQueries = 0;          // Out-of-budget DDA queries (that take too long)
    size_t svfgStrongUpdates = 0;   // Count of SVFG strong update stores

    auto totalStart = std::chrono::steady_clock::now();

    if (mode == "ander") {
        // Andersen inclusion-based analysis (flow-insensitive, context-insensitive)
        anderPtr = AndersenWaveDiff::createAndersenWaveDiff(pag);
        auto totalEnd = std::chrono::steady_clock::now();
        totalTimeUs = std::chrono::duration<double, std::micro>(totalEnd - totalStart).count();
        auxTimeUs = totalTimeUs;
        solveTimeUs = totalTimeUs;
        primaryPTA = anderPtr;
        aliasQueryPTA = anderPtr;
    } else if (mode == "cxt") {
        // ContextDDA as standalone AUX: query DDA for every load/store/indirect-call pointer
        cxtAuxPtr = std::make_unique<ContextDDAAuxPTA>(pag);
        cxtAuxPtr->analyze();
        auto totalEnd = std::chrono::steady_clock::now();
        totalTimeUs = std::chrono::duration<double, std::micro>(totalEnd - totalStart).count();
        auxTimeUs = cxtAuxPtr->getAuxAnalysisTimeUs();
        solveTimeUs = auxTimeUs;
        oobQueries = cxtAuxPtr->getNumOutOfBudgetQueries();
        primaryPTA = cxtAuxPtr.get();
        aliasQueryPTA = cxtAuxPtr.get();
    } else if (mode == "fspta-ander") {
        // Baseline staged sparse: Andersen AUX + flow-sensitive SFSA
        fsPtr = std::make_unique<FlowSensitive>(pag);
        fsPtr->analyze();
        auto totalEnd = std::chrono::steady_clock::now();
        totalTimeUs = std::chrono::duration<double, std::micro>(totalEnd - totalStart).count();
        auxTimeUs = fsPtr->getAuxTimeUs();
        svfgBuildTimeUs = fsPtr->getSvfgBuildTimeUs();
        solveTimeUs = fsPtr->getPrimarySolveTimeUs();
        svfgStrongUpdates = fsPtr->getStrongUpdateStores().count();
        primaryPTA = fsPtr.get();
        aliasQueryPTA = fsPtr.get();
    } else if (mode == "fspta-dda") {
        // ContextDDA AUX + flow-sensitive SFSA (new two-stage sparse analysis)
        fsDdaPtr = std::make_unique<ContextAuxFlowSensitive>(pag);
        fsDdaPtr->analyze();
        auto totalEnd = std::chrono::steady_clock::now();
        totalTimeUs = std::chrono::duration<double, std::micro>(totalEnd - totalStart).count();
        auxTimeUs = fsDdaPtr->getAuxTimeUs();
        svfgBuildTimeUs = fsDdaPtr->getSvfgBuildTimeUs();
        solveTimeUs = fsDdaPtr->getPrimarySolveTimeUs();
        oobQueries = fsDdaPtr->getContextDDAAuxPTA()->getNumOutOfBudgetQueries();
        svfgStrongUpdates = fsDdaPtr->getStrongUpdateStores().count();
        primaryPTA = fsDdaPtr.get();
        aliasQueryPTA = fsDdaPtr.get();
    } else {
        std::cerr << "Unknown -exp-mode: " << mode << "\n";
        LLVMModuleSet::releaseLLVMModuleSet();
        return 1;
    }
    double peakRssMB = getPeakRssMB();
    // Collect all pointers that appear as load/store operands or indirect call targets
    OrderedNodeSet loadStorePtrs;
    OrderedNodeSet indCallPtrs;
    OrderedNodeSet queriedPtrs;
    // Map function -> dereference pointers in that function (for intraprocedural NoAlias queries)
    std::map<const FunObjVar*, std::set<NodeID>> funToDerefPtrs;
    for (const SVFStmt* stmt : pag->getSVFStmtSet(SVFStmt::Load)) {
        const LoadStmt* load = SVFUtil::cast<LoadStmt>(stmt);
        NodeID ptrId = load->getRHSVarID();
        if (pag->isValidTopLevelPtr(pag->getSVFVar(ptrId))) {
            loadStorePtrs.insert(ptrId);
            queriedPtrs.insert(ptrId);
            if (stmt->getICFGNode() && stmt->getICFGNode()->getFun())
                funToDerefPtrs[stmt->getICFGNode()->getFun()].insert(ptrId);
        }
    }

    size_t numStores = 0;
    size_t numSingletonStores = 0;
    size_t numStrongUpdateStores = 0;
    for (const SVFStmt* stmt : pag->getSVFStmtSet(SVFStmt::Store)) {
        const StoreStmt* store = SVFUtil::cast<StoreStmt>(stmt);
        NodeID ptrId = store->getLHSVarID();
        if (pag->isValidTopLevelPtr(pag->getSVFVar(ptrId))) {
            loadStorePtrs.insert(ptrId);
            queriedPtrs.insert(ptrId);
            if (stmt->getICFGNode() && stmt->getICFGNode()->getFun()) funToDerefPtrs[stmt->getICFGNode()->getFun()].insert(ptrId);
            ++numStores;
            const PointsTo& pts = primaryPTA->getPts(ptrId);
            if (pts.count() == 1) ++numSingletonStores;
            if (isStrongUpdateStoreStatic(primaryPTA, pag, ptrId)) ++numStrongUpdateStores;
        }
    }

    // Indirect call pointers (function pointers and vtable pointers)
    for (const auto& item : pag->getIndirectCallsites()) {
        const CallICFGNode* cs = item.first;
        NodeID ptrId = 0;
        if (cs->isVirtualCall()) {
            if (cs->getVtablePtr()) ptrId = cs->getVtablePtr()->getId();
        } else {
            ptrId = item.second;
        }
        if (ptrId != 0 && pag->isValidTopLevelPtr(pag->getSVFVar(ptrId))) {
            indCallPtrs.insert(ptrId);
            queriedPtrs.insert(ptrId);
        }
    }

    // Compute average points-to set sizes for different pointer categories
    size_t totalQueriedPts = 0;
    for (NodeID id : queriedPtrs) totalQueriedPts += primaryPTA->getPts(id).count();
    double avgQueriedPts = queriedPtrs.empty() ? 0.0 : static_cast<double>(totalQueriedPts) / static_cast<double>(queriedPtrs.size());
    size_t totalLoadStorePts = 0;
    for (NodeID id : loadStorePtrs) totalLoadStorePts += primaryPTA->getPts(id).count();
    double avgLoadStorePts = loadStorePtrs.empty() ? 0.0 : static_cast<double>(totalLoadStorePts) / static_cast<double>(loadStorePtrs.size());
    OrderedNodeSet& allTopLvl = pag->getAllValidPtrs();
    size_t totalTopLvlPts = 0;
    for (NodeID id : allTopLvl) totalTopLvlPts += primaryPTA->getPts(id).count();
    double avgTopLvlPts = allTopLvl.empty() ? 0.0 : static_cast<double>(totalTopLvlPts) / static_cast<double>(allTopLvl.size());

    // Weber et al. NoAlias metric: fraction of intraprocedural pointer pairs proven NoAlias
    // iterate all pairs of deref pointers within each function
    uint64_t aliasQueriesTotal = 0;
    uint64_t aliasQueriesNoAlias = 0;
    for (const auto& kv : funToDerefPtrs) {
        std::vector<NodeID> ptrs(kv.second.begin(), kv.second.end());
        for (size_t i = 0; i < ptrs.size(); ++i) {
            for (size_t j = i + 1; j < ptrs.size(); ++j) {
                ++aliasQueriesTotal;
                if (aliasQueryPTA->alias(ptrs[i], ptrs[j]) == AliasResult::NoAlias) ++aliasQueriesNoAlias;
            }
        }
    }
    double noAliasFraction = aliasQueriesTotal > 0 ? static_cast<double>(aliasQueriesNoAlias) / static_cast<double>(aliasQueriesTotal) : 0.0;

    // Export static points-to for runtime verification if requested
    if (!ExpStaticPtsOut().empty()) dumpStaticPtsForVerification(ExpStaticPtsOut(), primaryPTA, pag);

    // Output CSV with all metrics: timing, memory, precision, alias, call graph
    std::ostringstream csv;
    csv << std::fixed << std::setprecision(4);
    csv << "mode,pag_build_time_us,aux_time_us,svfg_build_time_us,solve_time_us,"
        << "total_time_us,peak_rss_mb,num_queried_ptrs,num_load_store_ptrs,"
        << "num_toplvl_ptrs,avg_queried_pts_size,avg_load_store_pts_size,"
        << "avg_toplvl_pts_size,num_stores,num_singleton_stores,"
        << "num_strong_update_stores,svfg_strong_updates,alias_queries_total,"
        << "alias_queries_no_alias,no_alias_fraction,ind_call_edges_resolved,"
        << "oob_queries\n";
    csv << mode << ","
        << pagBuildTimeUs << ","
        << auxTimeUs << ","
        << svfgBuildTimeUs << ","
        << solveTimeUs << ","
        << totalTimeUs << ","
        << peakRssMB << ","
        << queriedPtrs.size() << ","
        << loadStorePtrs.size() << ","
        << allTopLvl.size() << ","
        << avgQueriedPts << ","
        << avgLoadStorePts << ","
        << avgTopLvlPts << ","
        << numStores << ","
        << numSingletonStores << ","
        << numStrongUpdateStores << ","
        << svfgStrongUpdates << ","
        << aliasQueriesTotal << ","
        << aliasQueriesNoAlias << ","
        << noAliasFraction << ","
        << primaryPTA->getNumOfResolvedIndCallEdge() << ","
        << oobQueries << "\n";

    if (!ExpCsvOut().empty()) {
        std::ofstream cf(ExpCsvOut());
        cf << csv.str();
    } else {
        std::cout << csv.str();
    }

    // Clean up analysis objects
    fsDdaPtr.reset();
    fsPtr.reset();
    cxtAuxPtr.reset();
    AndersenWaveDiff::releaseAndersenWaveDiff();
    LLVMModuleSet::releaseLLVMModuleSet();
    return 0;
}
