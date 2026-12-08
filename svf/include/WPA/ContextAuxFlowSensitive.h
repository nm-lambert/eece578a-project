#ifndef CONTEXTAUXFLOWSENSITIVE_H_
#define CONTEXTAUXFLOWSENSITIVE_H_

#include "DDA/ContextDDA.h"
#include "DDA/DDAClient.h"
#include "MemoryModel/PointerAnalysisImpl.h"
#include "WPA/FlowSensitive.h"

#include <memory>

namespace SVF {

class AndersenWaveDiff;

/**
 * WholeProgramAuxDDAClient - Adapts demand-driven ContextDDA for whole-program AUX stage
 * 
 * Instead of querying DDA on demand (single pointer), this client collects ALL pointers
 * that appear as:
 *   - Indirect call targets (function pointers or C++ vtable pointers)
 *   - LoadStmt pointer operands (RHS of load instructions)
 *   - StoreStmt pointer operands (LHS of store instructions)
 * 
 * Indirect call targets are queried FIRST so ContextDDA resolves call/return edges
 * in its SVFG before load/store pointers are queried. This ensures the call graph
 * is fully constructed when analyzing data-flow through function calls.
 * 
 * Andersen pre-filter: if Andersen's analysis yields ≤1 target, skip DDA query
 * and use Andersen's result directly (sound optimization, ~78% queries saved).
 */
class WholeProgramAuxDDAClient : public DDAClient {
public:
    WholeProgramAuxDDAClient() = default;
    ~WholeProgramAuxDDAClient() override = default;

    // Collect all candidate query pointers from the PAG
    OrderedNodeSet& collectCandidateQueries(PAG* p) override;
    // Answer all collected queries using ContextDDA (with Andersen pre-filter)
    void answerQueries(PointerAnalysis* pta) override;

    inline const OrderedNodeSet& getIndCallQueries() const { return indCallQueries; }
    inline const OrderedNodeSet& getLoadStoreQueries() const { return loadStoreQueries; }
    inline const OrderedNodeSet& getPreFilteredQueries() const { return preFilteredQueries; }
    inline const std::map<NodeID, PointsTo>& getPreFilteredPts() const { return preFilteredPts; }

private:
    OrderedNodeSet indCallQueries;          // Pointers used as indirect call targets
    OrderedNodeSet loadStoreQueries;        // Pointers used as load RHS or store LHS
    OrderedNodeSet preFilteredQueries;      // Queries answered by Andersen pre-filter
    std::map<NodeID, PointsTo> preFilteredPts; // Andersen's points-to for pre-filtered queries
};

/**
 * ContextDDAAuxPTA - Wraps ContextDDA as a BVDataPTAImpl (bitvector points-to)
 * 
 * This class adapts the demand-driven ContextDDA (which uses context-qualified
 * CxtPtSet) into a standard bitvector-based PTA interface. It:
 * 1. Runs ContextDDA with WholeProgramAuxDDAClient to query all pointers
 * 2. Projects context-qualified results to creation-site NodeIDs (bitvectors)
 * 3. Builds pruned indirect call graph from ContextDDA's IndCallMap
 * 4. Provides lazy DDA queries for callsite parameters/returns not explicitly queried
 * 5. Falls back to Andersen for address-taken ObjVars not in DDA's SVFG
 */
class ContextDDAAuxPTA : public BVDataPTAImpl {
public:
    explicit ContextDDAAuxPTA(PAG* _pag);
    ~ContextDDAAuxPTA() override = default;

    void analyze() override;                    // Run AUX: ContextDDA + projection + call graph
    const PointsTo& getPts(NodeID id) override; // Get points-to (cached, lazy, or fallback)

    inline bool hasExplicitAuxPts(NodeID id) const {
        return explicitQueries.count(id) > 0;
    }

    inline const OrderedNodeSet& getExplicitQueries() const {
        return explicitQueries;
    }

    inline ContextDDA* getContextDDA() const { return dda.get(); }
    AndersenWaveDiff* getAndersenAnalysis() const; // Access underlying Andersen for pre-filter

    inline double getAuxAnalysisTimeUs() const { return auxAnalysisTimeUs; }
    size_t getNumOutOfBudgetQueries() const;       // Count of DDA queries exceeding budget

    const std::string PTAName() const override {
        return "ContextDDAAuxPTA";
    }

private:
    WholeProgramAuxDDAClient client;
    std::unique_ptr<ContextDDA> dda;
    OrderedNodeSet explicitQueries;   // Pointers explicitly queried via DDA
    OrderedNodeSet lazyQueries;       // Pointers lazily queried on first getPts()
    double auxAnalysisTimeUs;
};

/**
 * ContextAuxFlowSensitive - Two-stage sparse pointer analysis
 * 
 * Stage 1 (AUX): Context-sensitive, flow-insensitive
 *   ContextDDAAuxPTA queries ContextDDA for all load/store/indirect-call pointers.
 *   Contexts are preserved during backward traversal and indirect call resolution.
 *   After querying, context-qualified points-to sets (CxtPtSet) are projected to
 *   creation-site NodeIDs (bitvectors). Context-pruned indirect call graph is transferred.
 * 
 * Stage 2 (Primary / SFSA): Context-insensitive, flow-sensitive
 *   Builds PTR-only SVFG from AUX results via memSSA.buildPTROnlySVFG(auxPTA).
 *   Performs flow-sensitive propagation on the sparse SVFG/MemSSA.
 *   ALL propagation is bounded by AUX results via filterPtsByAux():
 *     - Intersects source points-to with AUX's points-to for destination variable
 *     - Handles field-insensitive objects, base objects, and field expansion
 *   Call graph updates are intersected with AUX's indirect call map.
 */
class ContextAuxFlowSensitive : public FlowSensitive {
public:
    explicit ContextAuxFlowSensitive(PAG* _pag);
    ~ContextAuxFlowSensitive() override = default;

    void initialize() override;  // Run AUX, then build SVFG from AUX
    void finalize() override;

    BVDataPTAImpl* getAuxPTA() const override {
        return auxPTA.get();
    }

    inline ContextDDAAuxPTA* getContextDDAAuxPTA() const {
        return auxPTA.get();
    }

    const std::string PTAName() const override {
        return "ContextAuxFlowSensitive";
    }

    static inline bool classof(const ContextAuxFlowSensitive*) {
        return true;
    }
    static inline bool classof(const PointerAnalysis* pta) {
        return pta->getAnalysisTy() == PTATY::FSSPARSE_DDA_WPA;
    }

protected:
    // Override propagation methods to apply AUX filtering
    bool updateCallGraph(const CallSiteToFunPtrMap& callsites) override;   // Intersect with AUX call graph
    bool propagateFromAPToFP(const ActualParmSVFGNode* ap, const SVFGNode* dst) override;  // AUX-filtered
    bool propagateFromFRToAR(const FormalRetSVFGNode* fr, const SVFGNode* dst) override;  // AUX-filtered
    bool processAddr(const AddrSVFGNode* addr) override;                    // AUX-filtered
    bool processCopy(const CopySVFGNode* copy) override;                    // AUX-filtered
    bool processPhi(const PHISVFGNode* phi) override;                       // AUX-filtered
    bool processGep(const GepSVFGNode* edge) override;                      // AUX-filtered
    bool processLoad(const LoadSVFGNode* load) override;                    // AUX-filtered

private:
    // Intersect source points-to with AUX results for destination variable
    void filterPtsByAux(NodeID dstVar, const PointsTo& srcPts, PointsTo& filtered);
    // Union filtered points-to into destination
    bool unionFilteredPts(NodeID dstVar, const PointsTo& srcPts);

    std::unique_ptr<ContextDDAAuxPTA> auxPTA;
};

} // End namespace SVF

#endif /* CONTEXTAUXFLOWSENSITIVE_H_ */
