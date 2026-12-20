"""Structured-data rules shared by the crawler (audit) and the page inspector.

Simplified from Google's rich-result documentation: the fields that most often go missing.
"""

from __future__ import annotations

REQUIRED = {
    "Article": ("headline", "author", "datePublished"),
    "BlogPosting": ("headline", "author", "datePublished"),
    "NewsArticle": ("headline", "author", "datePublished"),
    "Organization": ("name", "url"),
    "LocalBusiness": ("name", "address"),
    "ProfessionalService": ("name", "address"),
    "Product": ("name", "offers"),
    "FAQPage": ("mainEntity",),
    "BreadcrumbList": ("itemListElement",),
    "WebSite": ("name", "url"),
    "Person": ("name",),
    "Event": ("name", "startDate", "location"),
    "Recipe": ("name", "image", "recipeIngredient"),
    "HowTo": ("name", "step"),
    "VideoObject": ("name", "thumbnailUrl", "uploadDate"),
    "Review": ("itemReviewed", "reviewRating", "author"),
    "JobPosting": ("title", "datePosted", "description", "hiringOrganization"),
    "Course": ("name", "description", "provider"),
    "SoftwareApplication": ("name", "offers"),
}
RECOMMENDED = {
    "Article": ("image", "dateModified", "publisher"),
    "BlogPosting": ("image", "dateModified", "publisher"),
    "NewsArticle": ("image", "dateModified", "publisher"),
    "Organization": ("logo", "sameAs", "contactPoint"),
    "LocalBusiness": ("telephone", "openingHoursSpecification", "geo", "url"),
    "ProfessionalService": ("telephone", "url"),
    "Product": ("image", "description", "aggregateRating", "brand"),
    "Person": ("sameAs", "jobTitle"),
    "Event": ("image", "description", "endDate"),
}
# Types Google no longer shows as rich results (Search Central updates 2023-2026). The markup is harmless and other
# systems may read it, but a missing field on these is not worth fixing for Google.
NO_RICH_RESULT = {
    "FAQPage": "FAQ rich results stopped for all sites on 7 May 2026",
    "HowTo": "HowTo rich results stopped in 2023",
    "Course": "Course info rich results were phased out in June 2025",
    "ClaimReview": "Fact-check rich results were phased out in June 2025",
    "SpecialAnnouncement": "Special announcement rich results were phased out in June 2025",
    "Occupation": "Estimated salary rich results were phased out in June 2025",
    "Car": "Vehicle listing rich results were phased out in June 2025",
    "Vehicle": "Vehicle listing rich results were phased out in June 2025",
    "Quiz": "Practice problem rich results were deprecated in November 2025",
    "Dataset": "Dataset markup is used only by Google Dataset Search since November 2025",
}
ARTICLE_TYPES = {"Article", "BlogPosting", "NewsArticle", "TechArticle", "Report", "ScholarlyArticle"}
# schema.org types under Organization and under LocalBusiness (Plumber, Dentist, Restaurant ...), from the
# schema.org vocabulary CSV (schemaorg-current-https-types.csv, fetched 2026-11-14). Specific subtypes are what
# Google recommends for local businesses, so every one of them counts as the site's business entity.
ORGANIZATION_TYPES = frozenset({
    "AccountingService", "AdultEntertainment", "Airline", "AmusementPark", "AnimalShelter", "ArchiveOrganization",
    "ArtGallery", "Attorney", "Audiology", "AutoBodyShop", "AutoDealer", "AutoPartsStore", "AutoRental",
    "AutoRepair", "AutoWash", "AutomatedTeller", "AutomotiveBusiness", "Bakery", "BankOrCreditUnion", "BarOrPub",
    "BeautySalon", "BedAndBreakfast", "BikeStore", "BookStore", "BowlingAlley", "Brewery", "CafeOrCoffeeShop",
    "Campground", "Casino", "ChildCare", "ClothingStore", "CollegeOrUniversity", "ComedyClub", "CommunityHealth",
    "ComputerStore", "Consortium", "ConvenienceStore", "Cooperative", "Corporation", "CovidTestingFacility",
    "DanceGroup", "DaySpa", "Dentist", "DepartmentStore", "Dermatology", "DiagnosticLab", "DietNutrition",
    "Distillery", "DryCleaningOrLaundry", "EducationalOrganization", "Electrician", "ElectronicsStore",
    "ElementarySchool", "Emergency", "EmergencyService", "EmploymentAgency", "EntertainmentBusiness", "ExerciseGym",
    "FastFoodRestaurant", "FinancialService", "FireStation", "Florist", "FoodEstablishment", "FundingAgency",
    "FundingScheme", "FurnitureStore", "GardenStore", "GasStation", "GeneralContractor", "Geriatric", "GolfCourse",
    "GovernmentOffice", "GovernmentOrganization", "GroceryStore", "Gynecologic", "HVACBusiness", "HairSalon",
    "HardwareStore", "HealthAndBeautyBusiness", "HealthClub", "HighSchool", "HobbyShop",
    "HomeAndConstructionBusiness", "HomeGoodsStore", "Hospital", "Hostel", "Hotel", "HousePainter", "IceCreamShop",
    "IndividualPhysician", "InsuranceAgency", "InternetCafe", "JewelryStore", "LegalService", "Library",
    "LibrarySystem", "LiquorStore", "LocalBusiness", "Locksmith", "LodgingBusiness", "MedicalBusiness",
    "MedicalClinic", "MedicalOrganization", "MensClothingStore", "MiddleSchool", "Midwifery", "MobilePhoneStore",
    "Motel", "MotorcycleDealer", "MotorcycleRepair", "MovieRentalStore", "MovieTheater", "MovingCompany",
    "MusicGroup", "MusicStore", "NGO", "NailSalon", "NewsMediaOrganization", "NightClub", "Notary", "Nursing",
    "Obstetric", "OfficeEquipmentStore", "Oncologic", "OnlineBusiness", "OnlineMarketplace", "OnlineStore",
    "Ophthalmology", "Optician", "Optometric", "Organization", "Otolaryngologic", "OutletStore", "PawnShop",
    "Pediatric", "PerformingGroup", "PetStore", "Pharmacy", "Physician", "PhysiciansOffice", "Physiotherapy",
    "PlasticSurgery", "Plumber", "Podiatric", "PoliceStation", "PoliticalParty", "PostOffice", "Preschool",
    "PrimaryCare", "ProfessionalService", "Project", "Psychiatric", "PublicHealth", "PublicSwimmingPool",
    "RadioStation", "RealEstateAgent", "RecyclingCenter", "ResearchOrganization", "ResearchProject", "Resort",
    "Restaurant", "RoofingContractor", "School", "SearchRescueOrganization", "SelfStorage", "ShoeStore",
    "ShoppingCenter", "SkiResort", "SportingGoodsStore", "SportsActivityLocation", "SportsClub",
    "SportsOrganization", "SportsTeam", "StadiumOrArena", "Store", "TattooParlor", "TelevisionStation",
    "TennisComplex", "TheaterGroup", "TireShop", "TouristInformationCenter", "ToyStore", "TravelAgency",
    "VacationRental", "VeterinaryCare", "WholesaleStore", "Winery", "WorkersUnion",
})
LOCAL_BUSINESS_TYPES = frozenset({
    "AccountingService", "AdultEntertainment", "AmusementPark", "AnimalShelter", "ArchiveOrganization",
    "ArtGallery", "Attorney", "Audiology", "AutoBodyShop", "AutoDealer", "AutoPartsStore", "AutoRental",
    "AutoRepair", "AutoWash", "AutomatedTeller", "AutomotiveBusiness", "Bakery", "BankOrCreditUnion", "BarOrPub",
    "BeautySalon", "BedAndBreakfast", "BikeStore", "BookStore", "BowlingAlley", "Brewery", "CafeOrCoffeeShop",
    "Campground", "Casino", "ChildCare", "ClothingStore", "ComedyClub", "CommunityHealth", "ComputerStore",
    "ConvenienceStore", "CovidTestingFacility", "DaySpa", "Dentist", "DepartmentStore", "Dermatology",
    "DietNutrition", "Distillery", "DryCleaningOrLaundry", "Electrician", "ElectronicsStore", "Emergency",
    "EmergencyService", "EmploymentAgency", "EntertainmentBusiness", "ExerciseGym", "FastFoodRestaurant",
    "FinancialService", "FireStation", "Florist", "FoodEstablishment", "FurnitureStore", "GardenStore",
    "GasStation", "GeneralContractor", "Geriatric", "GolfCourse", "GovernmentOffice", "GroceryStore", "Gynecologic",
    "HVACBusiness", "HairSalon", "HardwareStore", "HealthAndBeautyBusiness", "HealthClub", "HobbyShop",
    "HomeAndConstructionBusiness", "HomeGoodsStore", "Hospital", "Hostel", "Hotel", "HousePainter", "IceCreamShop",
    "IndividualPhysician", "InsuranceAgency", "InternetCafe", "JewelryStore", "LegalService", "Library",
    "LiquorStore", "LocalBusiness", "Locksmith", "LodgingBusiness", "MedicalBusiness", "MedicalClinic",
    "MensClothingStore", "Midwifery", "MobilePhoneStore", "Motel", "MotorcycleDealer", "MotorcycleRepair",
    "MovieRentalStore", "MovieTheater", "MovingCompany", "MusicStore", "NailSalon", "NightClub", "Notary",
    "Nursing", "Obstetric", "OfficeEquipmentStore", "Oncologic", "Ophthalmology", "Optician", "Optometric",
    "Otolaryngologic", "OutletStore", "PawnShop", "Pediatric", "PetStore", "Pharmacy", "Physician",
    "PhysiciansOffice", "Physiotherapy", "PlasticSurgery", "Plumber", "Podiatric", "PoliceStation", "PostOffice",
    "PrimaryCare", "ProfessionalService", "Psychiatric", "PublicHealth", "PublicSwimmingPool", "RadioStation",
    "RealEstateAgent", "RecyclingCenter", "Resort", "Restaurant", "RoofingContractor", "SelfStorage", "ShoeStore",
    "ShoppingCenter", "SkiResort", "SportingGoodsStore", "SportsActivityLocation", "SportsClub", "StadiumOrArena",
    "Store", "TattooParlor", "TelevisionStation", "TennisComplex", "TireShop", "TouristInformationCenter",
    "ToyStore", "TravelAgency", "VacationRental", "WholesaleStore", "Winery",
})
ENTITY_TYPES = ORGANIZATION_TYPES | {"Person"}


def nodes(data) -> list[dict]:
    """Flatten JSON-LD (lists and @graph) into the top-level typed objects."""
    out: list[dict] = []
    stack = [data]
    while stack:
        node = stack.pop(0)
        if isinstance(node, list):
            stack[0:0] = node
        elif isinstance(node, dict):
            if "@graph" in node:
                g = node["@graph"]
                stack[0:0] = g if isinstance(g, list) else [g]
            if "@type" in node:
                out.append(node)
    return out


def types_of(node: dict) -> list[str]:
    t = node.get("@type")
    if isinstance(t, str):
        return [t]
    return [x for x in t if isinstance(x, str)] if isinstance(t, list) else []


def filled(v) -> bool:
    return v not in (None, "", [], {})


def rule_type(t: str) -> str:
    """The type whose field rules apply: a LocalBusiness subtype (Plumber) uses LocalBusiness's, an Organization
    subtype (NGO) uses Organization's, unless it has rules of its own."""
    if t in REQUIRED or t in RECOMMENDED:
        return t
    if t in LOCAL_BUSINESS_TYPES:
        return "LocalBusiness"
    if t in ORGANIZATION_TYPES:
        return "Organization"
    return t


def analyze(node: dict) -> list[dict]:
    """Per type on this node: missing required and recommended fields."""
    out = []
    for t in types_of(node) or ["(no type)"]:
        r = rule_type(t)
        out.append({"type": t,
                    "missing_required": [f for f in REQUIRED.get(r, ()) if not filled(node.get(f))],
                    "missing_recommended": [f for f in RECOMMENDED.get(r, ()) if not filled(node.get(f))]})
    return out
